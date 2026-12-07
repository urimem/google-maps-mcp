"""Unit tests: distance_km / travel times on every search_nearby ranking and
on search_places (Text Search) with an origin.

No network: every HTTP call is intercepted by respx.
Run with: .venv/bin/python -m pytest tests/
"""

import httpx
import pytest
import respx

from google_maps_mcp.client import ZERO_ROUTE_MAX_KM, _travel_info

from test_search_nearby_rank import (
    BASE_BODY, BASE_FIELD_MASK, LAT, LON, NEARBY_URL, PLACES,
    client, search, sent, summary,  # noqa: F401  (client is a fixture)
)

TEXT_URL = "https://places.googleapis.com/v1/places:searchText"
QUERY = "maternité urgences obstétricales"
TEXT_BODY = {"textQuery": QUERY, "maxResultCount": 5, "languageCode": "en"}
TEXT_BIAS = {
    "locationBias": {
        "circle": {"center": {"latitude": LAT, "longitude": LON}, "radius": 50000.0}
    }
}
DRIVE_ROUTING = {
    "origin": {"latitude": LAT, "longitude": LON},
    "travelMode": "DRIVE",
    "routingPreference": "TRAFFIC_AWARE",
}
TRAVEL_KEYS = {"travel_minutes", "road_km", "directions_url"}
SUMMARIES = [summary(600, 3000, "u-a"), {}, summary(300, 9000, "u-c")]


def ids(result):
    return [p["place_id"] for p in result["places"]]


# --- search_nearby: distance_km everywhere ----------------------------------

@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("rank", ["popularity", "distance"])
async def test_distance_km_without_travel_times(client, rank):
    route = respx.post(NEARBY_URL).mock(
        return_value=httpx.Response(200, json={"places": PLACES})
    )
    result = await search(client, rank=rank)
    body, mask = sent(route)
    assert "routingParameters" not in body and mask == BASE_FIELD_MASK
    assert ids(result) == ["a", "b", "c"]
    assert [p["distance_km"] for p in result["places"]] == [0.85, 0.05, 6.87]
    # No travel fields or block without travel_times.
    assert not TRAVEL_KEYS & set(result["places"][0])
    assert "travel" not in result and "sorted_by" not in result


@pytest.mark.asyncio
@respx.mock
async def test_distance_km_none_without_location(client):
    respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={
        "places": [{"id": "x", "displayName": {"text": "X"}}],
    }))
    result = await search(client)
    assert result["places"][0]["distance_km"] is None


# --- search_nearby: travel_times with any rank ------------------------------

@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("rank, rank_pref", [("popularity", None), ("distance", "DISTANCE")])
async def test_travel_times_keep_rank_order(client, rank, rank_pref):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={
        "places": PLACES, "routingSummaries": SUMMARIES,
    }))
    result = await search(client, rank=rank, travel_times=True)
    body, mask = sent(route)
    expected = {**BASE_BODY, "routingParameters": DRIVE_ROUTING}
    if rank_pref:
        expected["rankPreference"] = rank_pref
    assert body == expected
    assert mask == BASE_FIELD_MASK + ",routingSummaries"
    # Google's order kept (c is fastest but stays last), no sorted_by.
    assert ids(result) == ["a", "b", "c"]
    assert "sorted_by" not in result
    a, b, c = result["places"]
    assert (a["travel_minutes"], a["road_km"], a["directions_url"]) == (10.0, 3.0, "u-a")
    # Empty summary entry -> keys present with null values.
    assert {k: b[k] for k in TRAVEL_KEYS} == dict.fromkeys(TRAVEL_KEYS)
    assert c["travel_minutes"] == 5.0
    assert all(isinstance(p["distance_km"], float) for p in result["places"])
    assert result["travel"] == {
        "mode": "DRIVE", "traffic": "TRAFFIC_AWARE",
        "available": True, "missing": 1, "error": None,
    }


@pytest.mark.asyncio
@respx.mock
async def test_travel_times_walking_options_apply(client):
    route = respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={}))
    result = await search(client, travel_times=True, travel_mode="walking")
    assert sent(route)[0]["routingParameters"] == {
        "origin": {"latitude": LAT, "longitude": LON}, "travelMode": "WALK",
    }
    assert result["travel"]["mode"] == "WALK" and result["travel"]["traffic"] is None


@pytest.mark.asyncio
@respx.mock
async def test_travel_times_no_summaries(client):
    respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={"places": PLACES}))
    result = await search(client, travel_times=True)
    assert ids(result) == ["a", "b", "c"]
    assert all(p["travel_minutes"] is None and "road_km" in p for p in result["places"])
    assert result["travel"]["available"] is False
    assert result["travel"]["missing"] == 3


@pytest.mark.asyncio
@respx.mock
async def test_travel_times_400_retry_keeps_popularity(client):
    route = respx.post(NEARBY_URL).mock(side_effect=[
        httpx.Response(400, text="routing rejected"),
        httpx.Response(200, json={"places": PLACES}),
    ])
    result = await search(client, travel_times=True)
    assert route.call_count == 2
    assert sent(route, 1) == (BASE_BODY, BASE_FIELD_MASK)
    assert ids(result) == ["a", "b", "c"]  # popularity order, not re-sorted
    assert "sorted_by" not in result
    assert result["places"][0]["travel_minutes"] is None
    assert result["places"][0]["distance_km"] == 0.85
    assert result["travel"]["available"] is False
    assert result["travel"]["error"] == "400 - routing rejected"


@pytest.mark.asyncio
async def test_travel_times_validates_mode(client):
    with pytest.raises(ValueError, match="transit"):
        await search(client, travel_times=True, travel_mode="transit")


# --- zero-duration rule ------------------------------------------------------

def test_zero_route_far_from_origin_is_no_travel_time():
    # Zermatt, driving: Google returns {"duration": "0s"} (no distanceMeters)
    # for places 80-460 m away in a car-free town.
    zero = {"legs": [{"duration": "0s"}], "directionsUri": "u"}
    assert _travel_info(zero, 0.08) == {
        "travel_minutes": None, "road_km": None, "directions_url": "u",
    }
    # Place effectively at the origin: 0 is genuine.
    assert _travel_info(zero, ZERO_ROUTE_MAX_KM) == {
        "travel_minutes": 0.0, "road_km": 0.0, "directions_url": "u",
    }
    # Unknown straight-line distance: keep previous behaviour.
    assert _travel_info(zero)["travel_minutes"] == 0.0
    # Non-zero durations are never touched.
    assert _travel_info(summary(79, 224), 5.0)["travel_minutes"] == 1.3


@pytest.mark.asyncio
@respx.mock
async def test_zero_route_counted_missing_and_sorted_last(client):
    # a and c are far but get "0s"; b gets a real time.
    respx.post(NEARBY_URL).mock(return_value=httpx.Response(200, json={
        "places": PLACES,
        "routingSummaries": [summary(0), summary(79, 224), summary(0)],
    }))
    result = await search(client, rank="travel_time")
    assert ids(result) == ["b", "a", "c"]  # timed first, then by distance
    assert result["places"][1]["travel_minutes"] is None
    assert result["places"][1]["road_km"] is None
    assert result["travel"]["missing"] == 2
    assert result["sorted_by"] == "travel_time"


# --- search_places (Text Search) --------------------------------------------

async def text_search(client, **kwargs):
    return await client.search_places(QUERY, 5, **kwargs)


@pytest.mark.asyncio
@respx.mock
async def test_text_search_without_origin_unchanged(client):
    route = respx.post(TEXT_URL).mock(
        return_value=httpx.Response(200, json={"places": PLACES})
    )
    result = await text_search(client)
    assert sent(route) == (TEXT_BODY, BASE_FIELD_MASK)
    assert set(result) == {"query", "total_results", "places"}
    assert "distance_km" not in result["places"][0]


@pytest.mark.asyncio
@respx.mock
async def test_text_search_with_origin(client):
    route = respx.post(TEXT_URL).mock(
        return_value=httpx.Response(200, json={"places": [PLACES[2], PLACES[0], PLACES[1]]})
    )
    result = await text_search(client, origin_latitude=LAT, origin_longitude=LON)
    body, mask = sent(route)
    assert body == {**TEXT_BODY, **TEXT_BIAS}
    assert mask == BASE_FIELD_MASK  # no routingSummaries without travel_times
    assert ids(result) == ["c", "a", "b"]  # relevance order kept
    assert [p["distance_km"] for p in result["places"]] == [6.87, 0.85, 0.05]
    assert result["origin"] == {"latitude": LAT, "longitude": LON}
    assert "travel" not in result
    assert not TRAVEL_KEYS & set(result["places"][0])


@pytest.mark.asyncio
@respx.mock
async def test_text_search_with_origin_and_travel_times(client):
    route = respx.post(TEXT_URL).mock(return_value=httpx.Response(200, json={
        "places": PLACES, "routingSummaries": SUMMARIES,
    }))
    result = await text_search(
        client, origin_latitude=LAT, origin_longitude=LON, travel_times=True,
    )
    body, mask = sent(route)
    assert body == {**TEXT_BODY, **TEXT_BIAS, "routingParameters": DRIVE_ROUTING}
    assert mask == BASE_FIELD_MASK + ",routingSummaries"
    assert ids(result) == ["a", "b", "c"]
    assert result["places"][0]["travel_minutes"] == 10.0
    assert result["places"][1]["travel_minutes"] is None
    assert result["travel"] == {
        "mode": "DRIVE", "traffic": "TRAFFIC_AWARE",
        "available": True, "missing": 1, "error": None,
    }
    assert "sorted_by" not in result


@pytest.mark.asyncio
@respx.mock
async def test_text_search_400_retry(client):
    route = respx.post(TEXT_URL).mock(side_effect=[
        httpx.Response(400, text="bad routing"),
        httpx.Response(200, json={"places": PLACES}),
    ])
    result = await text_search(
        client, origin_latitude=LAT, origin_longitude=LON, travel_times=True,
        travel_mode="two_wheeler",
    )
    assert route.call_count == 2
    assert sent(route, 1) == ({**TEXT_BODY, **TEXT_BIAS}, BASE_FIELD_MASK)
    assert result["travel"]["error"] == "400 - bad routing"
    assert result["travel"]["available"] is False
    assert all(p["travel_minutes"] is None and p["distance_km"] for p in result["places"])


@pytest.mark.asyncio
@respx.mock
async def test_text_search_non_400_raises(client):
    respx.post(TEXT_URL).mock(return_value=httpx.Response(403, text="BILLING_DISABLED"))
    with pytest.raises(Exception, match="Google Maps API error: 403 - BILLING_DISABLED"):
        await text_search(client, origin_latitude=LAT, origin_longitude=LON, travel_times=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs, match", [
    ({"travel_times": True}, "needs origin"),
    ({"origin_latitude": LAT}, "both"),
    ({"origin_longitude": LON}, "both"),
    ({"origin_latitude": LAT, "origin_longitude": LON, "travel_times": True,
      "travel_mode": "transit"}, "transit"),
])
async def test_text_search_invalid_args(client, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await text_search(client, **kwargs)


@pytest.mark.asyncio
@respx.mock
async def test_text_search_travel_params_ignored_without_travel_times(client):
    route = respx.post(TEXT_URL).mock(return_value=httpx.Response(200, json={}))
    await text_search(client, origin_latitude=LAT, origin_longitude=LON,
                      travel_mode="bogus", traffic="bogus")
    assert "routingParameters" not in sent(route)[0]
