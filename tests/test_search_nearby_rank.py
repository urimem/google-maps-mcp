"""Unit tests for search_nearby's `rank` option.

No network: every HTTP call is intercepted by respx and answered with a fake
response. Run with: uv run --group dev pytest tests/test_search_nearby_rank.py
"""

import json

import httpx
import pytest
import respx

from google_maps_mcp.client import GoogleMapsClient, _parse_seconds, _travel_info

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


# --- rank="travel_time" ------------------------------------------------------

def summary(seconds=None, meters=None, uri=None):
    leg = {}
    if seconds is not None:
        leg["duration"] = f"{seconds}s"
    if meters is not None:
        leg["distanceMeters"] = meters
    s = {"legs": [leg]}
    if uri:
        s["directionsUri"] = uri
    return s


@pytest.mark.asyncio
@respx.mock
async def test_travel_time_driving_request(client):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={}))
    await search(client, rank="travel_time")
    body, mask = sent(route)
    assert body == {
        **BASE_BODY,
        "rankPreference": "DISTANCE",
        "routingParameters": {
            "origin": {"latitude": LAT, "longitude": LON},
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_AWARE",
        },
    }
    assert mask == BASE_FIELD_MASK + ",routingSummaries"


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("mode, google_mode", [("walking", "WALK"), ("bicycling", "BICYCLE")])
async def test_travel_time_no_routing_preference_for_walk_and_bicycle(client, mode, google_mode):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={}))
    result = await search(client, rank="travel_time", travel_mode=mode, traffic="optimal")
    routing = sent(route)[0]["routingParameters"]
    assert routing == {"origin": {"latitude": LAT, "longitude": LON}, "travelMode": google_mode}
    assert result["travel"]["traffic"] is None


@pytest.mark.asyncio
@respx.mock
async def test_two_wheeler_traffic_optimal(client):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={}))
    await search(client, rank="travel_time", travel_mode="two_wheeler", traffic="optimal")
    routing = sent(route)[0]["routingParameters"]
    assert routing["travelMode"] == "TWO_WHEELER"
    assert routing["routingPreference"] == "TRAFFIC_AWARE_OPTIMAL"


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("rank", ["popularity", "distance"])
async def test_travel_params_ignored_without_travel_time(client, rank):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={}))
    # Even invalid values are ignored: they are not used.
    await search(client, rank=rank, travel_mode="transit", traffic="bogus")
    body, mask = sent(route)
    expected = dict(BASE_BODY)
    if rank == "distance":
        expected["rankPreference"] = "DISTANCE"
    assert body == expected
    assert mask == BASE_FIELD_MASK


@pytest.mark.asyncio
async def test_transit_rejected(client):
    with pytest.raises(ValueError, match="transit"):
        await search(client, rank="travel_time", travel_mode="transit")


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs, match", [
    ({"travel_mode": "flying"}, "travel_mode"),
    ({"traffic": "heavy"}, "traffic"),
])
async def test_invalid_travel_params_rejected(client, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await search(client, rank="travel_time", **kwargs)


def test_parse_seconds():
    assert _parse_seconds("597s") == 597.0
    assert _parse_seconds("1.5s") == 1.5
    assert _parse_seconds("597") is None
    assert _parse_seconds("abcs") is None
    assert _parse_seconds(597) is None
    assert _parse_seconds(None) is None


def test_travel_info():
    assert _travel_info(summary(597, 2607, "https://maps/x")) == {
        "travel_minutes": 9.9, "road_km": 2.61, "directions_url": "https://maps/x",
    }
    empty = {"travel_minutes": None, "road_km": None, "directions_url": None}
    assert _travel_info(None) == empty
    assert _travel_info({}) == empty
    assert _travel_info({"legs": []}) == empty
    # Missing duration only.
    assert _travel_info(summary(meters=1000)) == {
        "travel_minutes": None, "road_km": 1.0, "directions_url": None,
    }
    # Place at the origin: Google sends "0s" and omits distanceMeters (proto3
    # drops zero ints). Seen live in Rome.
    assert _travel_info({"legs": [{"duration": "0s"}]}) == {
        "travel_minutes": 0.0, "road_km": 0.0, "directions_url": None,
    }


@pytest.mark.asyncio
@respx.mock
async def test_travel_time_pairs_by_index_and_sorts_fastest_first(client):
    # Google order a, b, c. Travel times: a=10 min, b=none, c=5 min.
    respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={
        "places": PLACES,
        "routingSummaries": [summary(600, 3000, "u-a"), summary(meters=500), summary(300, 9000, "u-c")],
    }))
    result = await search(client, rank="travel_time")
    ids = [p["place_id"] for p in result["places"]]
    assert ids == ["c", "a", "b"]  # timed places by minutes, untimed last
    by_id = {p["place_id"]: p for p in result["places"]}
    assert by_id["c"]["travel_minutes"] == 5.0 and by_id["c"]["road_km"] == 9.0
    assert by_id["c"]["directions_url"] == "u-c"
    assert by_id["a"]["travel_minutes"] == 10.0 and by_id["a"]["directions_url"] == "u-a"
    assert by_id["b"]["travel_minutes"] is None and by_id["b"]["road_km"] == 0.5
    assert all(isinstance(p["distance_km"], float) for p in result["places"])
    assert result["sorted_by"] == "travel_time"
    assert result["travel"] == {
        "mode": "DRIVE", "traffic": "TRAFFIC_AWARE",
        "available": True, "missing": 1, "error": None,
    }


@pytest.mark.asyncio
@respx.mock
async def test_untimed_places_sorted_by_distance(client):
    # Only c has a time; a and b (no time) follow, nearest first: b (~0.1 km) before a (~1 km).
    respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={
        "places": PLACES,
        "routingSummaries": [{}, {}, summary(300)],
    }))
    result = await search(client, rank="travel_time")
    assert [p["place_id"] for p in result["places"]] == ["c", "b", "a"]


@pytest.mark.asyncio
@respx.mock
async def test_short_summaries_list_padded(client):
    respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={
        "places": PLACES,
        "routingSummaries": [summary(900)],
    }))
    result = await search(client, rank="travel_time")
    assert [p["place_id"] for p in result["places"]] == ["a", "b", "c"]
    assert result["travel"]["missing"] == 2


@pytest.mark.asyncio
@respx.mock
async def test_no_routing_summaries_sorted_by_distance(client):
    # Google order c, a, b; nearest is b, then a, then c.
    respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={
        "places": [PLACES[2], PLACES[0], PLACES[1]],
    }))
    result = await search(client, rank="travel_time")
    assert [p["place_id"] for p in result["places"]] == ["b", "a", "c"]
    assert all(p["travel_minutes"] is None for p in result["places"])
    assert result["sorted_by"] == "distance"
    assert result["travel"]["available"] is False
    assert result["travel"]["missing"] == 3
    assert result["travel"]["error"] is None


@pytest.mark.asyncio
@respx.mock
async def test_routing_rejected_400_retries_without_routing(client):
    route = respx.post(NEARBY_URL).mock(side_effect=[
        httpx.Response(400, text="TWO_WHEELER not supported here"),
        httpx.Response(200, json={"places": [PLACES[2], PLACES[0], PLACES[1]]}),
    ])
    result = await search(client, rank="travel_time", travel_mode="two_wheeler")
    assert route.call_count == 2
    first_body, first_mask = sent(route, 0)
    retry_body, retry_mask = sent(route, 1)
    assert "routingParameters" in first_body
    assert first_mask.endswith(",routingSummaries")
    assert retry_body == {**BASE_BODY, "rankPreference": "DISTANCE"}
    assert retry_mask == BASE_FIELD_MASK
    assert [p["place_id"] for p in result["places"]] == ["b", "a", "c"]
    assert result["sorted_by"] == "distance"
    assert result["travel"]["available"] is False
    assert "TWO_WHEELER not supported here" in result["travel"]["error"]
    assert result["travel"]["error"].startswith("400")


@pytest.mark.asyncio
@respx.mock
async def test_retry_failure_raises(client):
    respx.post(NEARBY_URL).mock(side_effect=[
        httpx.Response(400, text="bad routing"),
        httpx.Response(400, text="bad type"),
    ])
    with pytest.raises(Exception, match="Google Maps API error: 400 - bad type"):
        await search(client, rank="travel_time")


@pytest.mark.asyncio
@respx.mock
async def test_non_400_error_not_retried(client):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(403, text="BILLING_DISABLED"))
    with pytest.raises(Exception, match="Google Maps API error: 403 - BILLING_DISABLED"):
        await search(client, rank="travel_time")
    assert route.call_count == 1
