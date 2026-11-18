"""Unit tests for search_nearby's `rank` option.

No network: every HTTP call is intercepted by respx and answered with a fake
response. Run with: uv run --group dev pytest tests/test_search_nearby_rank.py
"""

import json

import httpx
import pytest
import respx

from google_maps_mcp.client import GoogleMapsClient

NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"

LAT, LON = 41.9028, 12.4964

# Request exactly as gmaps-mcp 0.1.3 sent it for
# search_nearby(LAT, LON, 1500, "hospital", 5). The default rank must not change it.
BASE_FIELD_MASK = ",".join([
    "places.id",
    "places.displayName",
    "places.formattedAddress",
    "places.nationalPhoneNumber",
    "places.internationalPhoneNumber",
    "places.websiteUri",
    "places.googleMapsUri",
    "places.rating",
    "places.userRatingCount",
    "places.priceLevel",
    "places.regularOpeningHours",
    "places.businessStatus",
    "places.types",
    "places.location",
])
BASE_BODY = {
    "locationRestriction": {
        "circle": {
            "center": {"latitude": LAT, "longitude": LON},
            "radius": 1500.0,
        }
    },
    "maxResultCount": 5,
    "languageCode": "en",
    "includedTypes": ["hospital"],
}


def place(pid, lat, lon):
    return {
        "id": pid,
        "displayName": {"text": f"Place {pid}"},
        "location": {"latitude": lat, "longitude": lon},
    }


PLACES = [place("a", 41.91, 12.50), place("b", 41.903, 12.497), place("c", 41.95, 12.55)]


@pytest.fixture
def client():
    return GoogleMapsClient(api_key="test-key")


def sent(route, i=0):
    """Return (body, field_mask) of the i-th request a respx route received."""
    request = route.calls[i].request
    return json.loads(request.content), request.headers["X-Goog-FieldMask"]


async def search(client, **kwargs):
    return await client.search_nearby(LAT, LON, 1500, "hospital", 5, **kwargs)


# --- rank="popularity" (default) and rank="distance" -------------------------

@pytest.mark.asyncio
@respx.mock
async def test_default_rank_request_identical_to_0_1_3(client):
    route = respx.post(NEARBY_URL).mock(
        return_value=httpx.Response(200, json={"places": PLACES})
    )
    result = await search(client)
    body, mask = sent(route)
    assert body == BASE_BODY
    assert mask == BASE_FIELD_MASK
    # Google's order kept, no new output fields.
    assert [p["place_id"] for p in result["places"]] == ["a", "b", "c"]
    assert set(result) == {"center", "radius_meters", "place_type", "total_results", "places"}


@pytest.mark.asyncio
@respx.mock
async def test_explicit_popularity_same_as_default(client):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={}))
    await search(client, rank="popularity")
    assert sent(route) == (BASE_BODY, BASE_FIELD_MASK)


@pytest.mark.asyncio
@respx.mock
async def test_distance_rank_adds_rank_preference_only(client):
    route = respx.post(NEARBY_URL).mock(
        return_value=httpx.Response(200, json={"places": PLACES})
    )
    result = await search(client, rank="distance")
    body, mask = sent(route)
    assert body == {**BASE_BODY, "rankPreference": "DISTANCE"}
    assert "routingParameters" not in body
    assert mask == BASE_FIELD_MASK
    assert [p["place_id"] for p in result["places"]] == ["a", "b", "c"]
    assert "sorted_by" not in result and "travel" not in result


@pytest.mark.asyncio
async def test_invalid_rank_rejected(client):
    with pytest.raises(ValueError, match="Invalid rank"):
        await search(client, rank="rating")
