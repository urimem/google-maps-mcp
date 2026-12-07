"""Google Maps Places API client."""

import math
import os
import re
from typing import Optional
import httpx


_PLACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

# search_nearby `rank` values -> Nearby Search `rankPreference`.
# None means "send no rankPreference" (Google's default: popularity).
# "travel_time" is not a Google ranking: we ask for the nearest places
# (DISTANCE) and re-sort them locally by routing-summary travel time.
RANK_PREFERENCES = {
    "popularity": None,
    "distance": "DISTANCE",
    "travel_time": "DISTANCE",
}

# search_nearby `travel_mode` / `traffic` -> routingParameters values.
# Mode names match the get_directions tool. TRANSIT is not supported by
# Places API routing summaries.
TRAVEL_MODES = {
    "driving": "DRIVE",
    "walking": "WALK",
    "bicycling": "BICYCLE",
    "two_wheeler": "TWO_WHEELER",
}
TRAFFIC = {
    "aware": "TRAFFIC_AWARE",
    "optimal": "TRAFFIC_AWARE_OPTIMAL",
    "off": "TRAFFIC_UNAWARE",
}
# routingPreference is only sent for these modes (it is meaningless for
# WALK / BICYCLE; older Google behaviour rejected it there).
TRAFFIC_MODES = {"DRIVE", "TWO_WHEELER"}

# A routed leg of "0s" for a place farther than this (straight line) is not a
# real travel time: Google snapped origin and destination to the same road
# point (seen in car-free Zermatt, driving, places 80-460 m away). Below it,
# the place is effectively at the origin and 0 is genuine.
ZERO_ROUTE_MAX_KM = 0.05

# search_places with an origin: soft-bias results to a circle around it
# (Google's maximum bias radius). Ignored by Google when the query names a
# place itself ("pharmacy in Lyon").
ORIGIN_BIAS_RADIUS_M = 50000.0


def _parse_seconds(value) -> Optional[float]:
    """Parse a protobuf Duration string like "597s" into seconds."""
    if not isinstance(value, str) or not value.endswith("s"):
        return None
    try:
        return float(value[:-1])
    except ValueError:
        return None


def _travel_info(summary: Optional[dict], distance_km: Optional[float] = None) -> dict:
    """Extract travel time, road distance and directions link from a RoutingSummary.

    Any missing piece becomes None rather than an error. `distance_km` is the
    straight-line distance to the place, used to reject bogus zero routes.
    """
    summary = summary or {}
    legs = summary.get("legs") or []
    leg = legs[0] if legs else {}
    seconds = _parse_seconds(leg.get("duration"))
    meters = leg.get("distanceMeters")
    if seconds == 0 and distance_km is not None and distance_km > ZERO_ROUTE_MAX_KM:
        # Zero-length route to a place that is not at the origin: no usable
        # travel time (see ZERO_ROUTE_MAX_KM).
        seconds = meters = None
    elif meters is None and seconds is not None:
        # proto3 JSON omits zero-valued ints: a routed leg without
        # distanceMeters is 0 m (place at the origin), not unknown.
        meters = 0
    return {
        "travel_minutes": round(seconds / 60, 1) if seconds is not None else None,
        "road_km": round(meters / 1000, 2) if isinstance(meters, (int, float)) else None,
        "directions_url": summary.get("directionsUri"),
    }


def _routing_parameters(latitude, longitude, travel_mode: str, traffic: str) -> dict:
    """Validate travel_mode / traffic and build Places API routingParameters."""
    if travel_mode == "transit":
        raise ValueError(
            "travel_mode='transit' is not supported: Google Places "
            "routing summaries have no transit mode. Use "
            f"{', '.join(TRAVEL_MODES)}, or get_directions for transit."
        )
    if travel_mode not in TRAVEL_MODES:
        raise ValueError(
            f"Invalid travel_mode: {travel_mode!r}. Expected one of: "
            f"{', '.join(TRAVEL_MODES)}."
        )
    if traffic not in TRAFFIC:
        raise ValueError(
            f"Invalid traffic: {traffic!r}. Expected one of: "
            f"{', '.join(TRAFFIC)}."
        )
    mode = TRAVEL_MODES[travel_mode]
    routing = {
        "origin": {"latitude": latitude, "longitude": longitude},
        "travelMode": mode,
    }
    if mode in TRAFFIC_MODES:
        routing["routingPreference"] = TRAFFIC[traffic]
    return routing


def _attach_travel(
    places: list,
    origin_lat: float,
    origin_lon: float,
    data: dict,
    routing: Optional[dict],
    travel_error: Optional[str],
) -> Optional[dict]:
    """Add distance_km to every place and, when routing was requested, the
    travel fields. Returns the top-level `travel` block (None without routing).

    Must run before anything reorders `places`: routingSummaries is parallel
    to the places list by index.
    """
    summaries = (data.get("routingSummaries") or []) if routing else []
    for i, place in enumerate(places):
        km = _haversine_km(origin_lat, origin_lon, place["latitude"], place["longitude"])
        place["distance_km"] = round(km, 2) if km is not None else None
        if routing is not None:
            place.update(_travel_info(summaries[i] if i < len(summaries) else None, km))
    if routing is None:
        return None
    missing = sum(1 for p in places if p["travel_minutes"] is None)
    return {
        "mode": routing["travelMode"],
        "traffic": routing.get("routingPreference"),
        "available": missing < len(places),
        "missing": missing,
        "error": travel_error,
    }


def _haversine_km(lat1, lon1, lat2, lon2) -> Optional[float]:
    """Straight-line distance in km between two points, or None if a coordinate is missing."""
    if None in (lat1, lon1, lat2, lon2):
        return None
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(a))


class GoogleMapsClient:
    """Client for Google Places API (New)."""
    
    def __init__(self, api_key: Optional[str] = None):
        """Initialize the client with an API key.
        
        Args:
            api_key: Google Maps API key. If not provided, reads from GOOGLE_MAPS_API_KEY env var.
        """
        self.api_key = api_key or os.getenv("GOOGLE_MAPS_API_KEY")
        if not self.api_key:
            raise ValueError("Google Maps API key is required. Set GOOGLE_MAPS_API_KEY env var or pass api_key.")
        
        self.base_url = "https://places.googleapis.com/v1/places:searchText"
        self.client = httpx.AsyncClient(timeout=30.0)
    
    async def search_places(
        self,
        query: str,
        max_results: int = 10,
        origin_latitude: Optional[float] = None,
        origin_longitude: Optional[float] = None,
        travel_times: bool = False,
        travel_mode: str = "driving",
        traffic: str = "aware",
    ) -> dict:
        """Search for places using Google Places API Text Search.

        Args:
            query: Search query like "coffee in San Francisco"
            max_results: Number of results to return (1-20). Default 10.
            origin_latitude / origin_longitude: Optional, both or neither. The
                  traveler's position: biases results to a 50 km circle around
                  it (unless the query names a place) and adds distance_km
                  (straight line) to each place. Google's order is kept.
            travel_times: Needs an origin. Also adds travel_minutes, road_km
                  and directions_url per place and a top-level `travel` block.
            travel_mode: Only with travel_times. "driving" (default),
                  "walking", "bicycling" or "two_wheeler".
            traffic: Only with travel_times and driving/two_wheeler.
                  "aware" (default), "optimal" or "off".

        Returns:
            Dictionary with query, total_results, and places list. With an
            origin, also `origin`; with travel_times, also `travel`.
        """
        if (origin_latitude is None) != (origin_longitude is None):
            raise ValueError("Pass both origin_latitude and origin_longitude, or neither.")
        has_origin = origin_latitude is not None
        if travel_times and not has_origin:
            raise ValueError(
                "travel_times=True needs origin_latitude and origin_longitude."
            )
        routing = (
            _routing_parameters(origin_latitude, origin_longitude, travel_mode, traffic)
            if travel_times else None
        )

        # API max is 20 per request
        max_results = min(max_results, 20)
        
        # Field mask - request only the fields we need
        field_mask = [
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
        ]
        
        body = {
            "textQuery": query,
            "maxResultCount": max_results,
            "languageCode": "en",
        }
        if has_origin:
            body["locationBias"] = {
                "circle": {
                    "center": {"latitude": origin_latitude, "longitude": origin_longitude},
                    "radius": ORIGIN_BIAS_RADIUS_M,
                }
            }

        data, travel_error = await self._post_with_routing(
            self.base_url, field_mask, body, routing
        )

        # Transform to clean format
        places = []
        for place_data in data.get("places", []):
            place = {
                "place_id": place_data.get("id"),
                "name": place_data.get("displayName", {}).get("text", ""),
                "address": place_data.get("formattedAddress", ""),
                
                # Contact info
                "phone": place_data.get("internationalPhoneNumber") or place_data.get("nationalPhoneNumber"),
                "phone_local": place_data.get("nationalPhoneNumber"),
                "website": place_data.get("websiteUri"),
                "google_maps_url": place_data.get("googleMapsUri"),
                
                # Business info
                "rating": place_data.get("rating"),
                "reviews_count": place_data.get("userRatingCount"),
                "price_level": place_data.get("priceLevel"),
                "business_status": place_data.get("businessStatus"),
                "types": place_data.get("types", []),
                
                # Location
                "latitude": place_data.get("location", {}).get("latitude"),
                "longitude": place_data.get("location", {}).get("longitude"),
                
                # Hours
                "is_open_now": place_data.get("regularOpeningHours", {}).get("openNow"),
                "opening_hours": place_data.get("regularOpeningHours", {}).get("weekdayDescriptions"),
            }
            places.append(place)

        result = {
            "query": query,
            "total_results": len(places),
            "places": places,
        }
        if not has_origin:
            return result
        travel = _attach_travel(
            places, origin_latitude, origin_longitude, data, routing, travel_error
        )
        result["origin"] = {"latitude": origin_latitude, "longitude": origin_longitude}
        if travel is not None:
            result["travel"] = travel
        return result
    
    async def get_place_details(self, place_id: str) -> dict:
        """Get detailed information about a specific place.

        Args:
            place_id: Google Place ID (e.g., "ChIJN1t_tDeuEmsRUsoyG83frY4").
                     Accepts the bare ID or the "places/<id>" form returned by
                     the Places API; both are validated to alphanumerics,
                     underscore, and hyphen only.

        Returns:
            Dictionary with detailed place information.
        """
        if place_id.startswith("places/"):
            place_id = place_id[len("places/"):]
        if not _PLACE_ID_PATTERN.match(place_id):
            raise ValueError(
                f"Invalid place_id format: {place_id!r}. Expected "
                f"alphanumerics, underscore, or hyphen only."
            )
        url = f"https://places.googleapis.com/v1/places/{place_id}"
        
        field_mask = [
            "id",
            "displayName",
            "formattedAddress",
            "nationalPhoneNumber",
            "internationalPhoneNumber",
            "websiteUri",
            "googleMapsUri",
            "rating",
            "userRatingCount",
            "priceLevel",
            "regularOpeningHours",
            "businessStatus",
            "types",
            "location",
            "reviews",
            "editorialSummary",
            "delivery",
            "dineIn",
            "takeout",
            "reservable",
            "servesBreakfast",
            "servesLunch",
            "servesDinner",
            "servesBeer",
            "servesWine",
            "servesBrunch",
            "servesVegetarianFood",
            "outdoorSeating",
            "liveMusic",
            "paymentOptions",
            "accessibilityOptions",
        ]
        
        headers = {
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": ",".join(field_mask),
        }
        
        try:
            response = await self.client.get(url, headers=headers)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as e:
            raise Exception(f"Google Maps API error: {e.response.status_code} - {e.response.text}")
        except httpx.RequestError as e:
            raise Exception(f"Request failed: {str(e)}")
        
        # Extract reviews
        reviews = []
        for review in data.get("reviews", [])[:5]:  # Limit to top 5 reviews
            reviews.append({
                "author": review.get("authorAttribution", {}).get("displayName"),
                "rating": review.get("rating"),
                "text": review.get("text", {}).get("text", ""),
                "time": review.get("relativePublishTimeDescription"),
            })
        
        return {
            "place_id": data.get("id"),
            "name": data.get("displayName", {}).get("text", ""),
            "address": data.get("formattedAddress", ""),
            "phone": data.get("internationalPhoneNumber") or data.get("nationalPhoneNumber"),
            "website": data.get("websiteUri"),
            "google_maps_url": data.get("googleMapsUri"),
            "rating": data.get("rating"),
            "reviews_count": data.get("userRatingCount"),
            "price_level": data.get("priceLevel"),
            "business_status": data.get("businessStatus"),
            "types": data.get("types", []),
            "latitude": data.get("location", {}).get("latitude"),
            "longitude": data.get("location", {}).get("longitude"),
            "is_open_now": data.get("regularOpeningHours", {}).get("openNow"),
            "opening_hours": data.get("regularOpeningHours", {}).get("weekdayDescriptions"),
            "editorial_summary": data.get("editorialSummary", {}).get("text"),
            "reviews": reviews,
            # Amenities
            "delivery": data.get("delivery"),
            "dine_in": data.get("dineIn"),
            "takeout": data.get("takeout"),
            "reservable": data.get("reservable"),
            "outdoor_seating": data.get("outdoorSeating"),
            "live_music": data.get("liveMusic"),
            "payment_options": data.get("paymentOptions"),
        }
    
    async def search_nearby(
        self,
        latitude: float,
        longitude: float,
        radius_meters: int = 1000,
        place_type: str = None,
        max_results: int = 10,
        rank: str = "popularity",
        travel_mode: str = "driving",
        traffic: str = "aware",
        travel_times: bool = False,
    ) -> dict:
        """Search for places near specific coordinates.

        Args:
            latitude: Latitude of the center point
            longitude: Longitude of the center point
            radius_meters: Search radius in meters (max 50000). Default 1000.
            place_type: Type of place to search for (e.g., "restaurant", "cafe", "hotel")
            max_results: Number of results to return (1-20). Default 10.
            rank: Result order. "popularity" (default, Google's ranking),
                  "distance" (nearest first), or "travel_time" (nearest places,
                  with travel time from the center, fastest first).
            travel_mode: Only when travel times are requested. "driving"
                  (default), "walking", "bicycling" or "two_wheeler".
            traffic: Only when travel times are requested, driving/two_wheeler.
                  "aware" (default), "optimal" or "off".
            travel_times: Add travel times from the center while keeping the
                  `rank` order. Implied by rank="travel_time".

        Returns:
            Dictionary with query info and places list. Every place has
            `distance_km` (straight line from the center). With travel times,
            also `travel` and per place `travel_minutes`, `road_km` and
            `directions_url`; rank="travel_time" also adds `sorted_by`.
        """
        if rank not in RANK_PREFERENCES:
            raise ValueError(
                f"Invalid rank: {rank!r}. Expected one of: "
                f"{', '.join(RANK_PREFERENCES)}."
            )

        # travel_mode / traffic are ignored unless travel times are requested.
        routing = None
        if travel_times or rank == "travel_time":
            routing = _routing_parameters(latitude, longitude, travel_mode, traffic)

        url = "https://places.googleapis.com/v1/places:searchNearby"
        max_results = min(max_results, 20)
        radius_meters = min(radius_meters, 50000)
        
        field_mask = [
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
        ]

        body = {
            "locationRestriction": {
                "circle": {
                    "center": {
                        "latitude": latitude,
                        "longitude": longitude
                    },
                    "radius": float(radius_meters)
                }
            },
            "maxResultCount": max_results,
            "languageCode": "en",
        }
        
        if place_type:
            body["includedTypes"] = [place_type]

        rank_preference = RANK_PREFERENCES[rank]
        if rank_preference:
            body["rankPreference"] = rank_preference

        data, travel_error = await self._post_with_routing(url, field_mask, body, routing)

        places = []
        for place_data in data.get("places", []):
            place = {
                "place_id": place_data.get("id"),
                "name": place_data.get("displayName", {}).get("text", ""),
                "address": place_data.get("formattedAddress", ""),
                "phone": place_data.get("internationalPhoneNumber") or place_data.get("nationalPhoneNumber"),
                "website": place_data.get("websiteUri"),
                "google_maps_url": place_data.get("googleMapsUri"),
                "rating": place_data.get("rating"),
                "reviews_count": place_data.get("userRatingCount"),
                "price_level": place_data.get("priceLevel"),
                "business_status": place_data.get("businessStatus"),
                "types": place_data.get("types", []),
                "latitude": place_data.get("location", {}).get("latitude"),
                "longitude": place_data.get("location", {}).get("longitude"),
                "is_open_now": place_data.get("regularOpeningHours", {}).get("openNow"),
                "opening_hours": place_data.get("regularOpeningHours", {}).get("weekdayDescriptions"),
            }
            places.append(place)

        # Pairs routingSummaries with places by index: before any re-sort.
        travel = _attach_travel(places, latitude, longitude, data, routing, travel_error)

        result = {
            "center": {"latitude": latitude, "longitude": longitude},
            "radius_meters": radius_meters,
            "place_type": place_type,
            "total_results": len(places),
            "places": places,
        }

        if rank == "travel_time":
            def by_distance(p):
                return p["distance_km"] if p["distance_km"] is not None else math.inf

            if travel["available"]:
                # Fastest first; places without a travel time go last, nearest first.
                places.sort(key=lambda p: (
                    p["travel_minutes"] is None,
                    p["travel_minutes"] if p["travel_minutes"] is not None else by_distance(p),
                ))
            else:
                places.sort(key=by_distance)
            result["sorted_by"] = "travel_time" if travel["available"] else "distance"

        if travel is not None:
            result["travel"] = travel
        return result

    async def _post_with_routing(
        self, url: str, field_mask: list, body: dict, routing: Optional[dict]
    ) -> tuple:
        """POST a Places search, optionally with routing summaries.

        Returns (data, travel_error). With `routing`, adds routingParameters
        and the top-level routingSummaries field mask entry; if Google rejects
        that with HTTP 400, retries once without routing and returns Google's
        error text as travel_error. Other failures raise the usual Exception.
        """
        travel_error = None
        try:
            if routing is None:
                return await self._post_json(url, field_mask, body), None
            try:
                # routingSummaries is a top-level response field, not places.*
                data = await self._post_json(
                    url, field_mask + ["routingSummaries"],
                    {**body, "routingParameters": routing},
                )
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 400:
                    raise
                # Google rejected the routing request: retry once without it.
                travel_error = f"{e.response.status_code} - {e.response.text}"
                data = await self._post_json(url, field_mask, body)
        except httpx.HTTPStatusError as e:
            raise Exception(f"Google Maps API error: {e.response.status_code} - {e.response.text}")
        except httpx.RequestError as e:
            raise Exception(f"Request failed: {str(e)}")
        return data, travel_error

    async def _post_json(self, url: str, field_mask: list, body: dict) -> dict:
        """POST a Places API (New) request and return the JSON response.

        Lets httpx.HTTPStatusError propagate so _post_with_routing can inspect
        the status code.
        """
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": ",".join(field_mask),
        }
        response = await self.client.post(url, headers=headers, json=body)
        response.raise_for_status()
        return response.json()

    async def get_directions(
        self,
        origin: str,
        destination: str,
        mode: str = "driving"
    ) -> dict:
        """Get directions between two places.
        
        Note: Requires Directions API to be enabled.
        
        Args:
            origin: Starting point (address or "lat,lng")
            destination: Ending point (address or "lat,lng")
            mode: Travel mode - "driving", "walking", "bicycling", or "transit"
        
        Returns:
            Dictionary with route information.
        """
        url = "https://maps.googleapis.com/maps/api/directions/json"
        
        params = {
            "origin": origin,
            "destination": destination,
            "mode": mode,
            "key": self.api_key,
        }
        
        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as e:
            raise Exception(f"Directions API error: {e.response.status_code} - {e.response.text}")
        except httpx.RequestError as e:
            raise Exception(f"Request failed: {str(e)}")
        
        if data.get("status") != "OK":
            error_msg = data.get("error_message", data.get("status", "Unknown error"))
            raise Exception(f"Directions API error: {error_msg}")
        
        routes = []
        for route in data.get("routes", []):
            legs = []
            for leg in route.get("legs", []):
                steps = []
                for step in leg.get("steps", []):
                    steps.append({
                        "instruction": step.get("html_instructions", "").replace("<b>", "").replace("</b>", ""),
                        "distance": step.get("distance", {}).get("text"),
                        "duration": step.get("duration", {}).get("text"),
                        "travel_mode": step.get("travel_mode"),
                    })
                
                legs.append({
                    "start_address": leg.get("start_address"),
                    "end_address": leg.get("end_address"),
                    "distance": leg.get("distance", {}).get("text"),
                    "duration": leg.get("duration", {}).get("text"),
                    "duration_in_traffic": leg.get("duration_in_traffic", {}).get("text"),
                    "steps": steps,
                })
            
            routes.append({
                "summary": route.get("summary"),
                "legs": legs,
                "warnings": route.get("warnings", []),
            })
        
        return {
            "origin": origin,
            "destination": destination,
            "mode": mode,
            "routes": routes,
        }
    
    async def geocode(self, address: str) -> dict:
        """Convert an address or place description to coordinates.
        
        Args:
            address: Address, place name, or location description
                    (e.g., "Eiffel Tower, Paris" or "123 Main St, NYC")
        
        Returns:
            Dictionary with formatted address and coordinates.
        """
        url = "https://maps.googleapis.com/maps/api/geocode/json"
        
        params = {
            "address": address,
            "key": self.api_key,
        }
        
        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as e:
            raise Exception(f"Geocoding API error: {e.response.status_code} - {e.response.text}")
        except httpx.RequestError as e:
            raise Exception(f"Request failed: {str(e)}")
        
        if data.get("status") != "OK":
            error_msg = data.get("error_message", data.get("status", "No results found"))
            raise Exception(f"Geocoding error: {error_msg}")
        
        results = data.get("results", [])
        if not results:
            raise Exception("No location found for this address")
        
        # Get the best match (first result)
        result = results[0]
        location = result.get("geometry", {}).get("location", {})
        
        return {
            "query": address,
            "formatted_address": result.get("formatted_address"),
            "latitude": location.get("lat"),
            "longitude": location.get("lng"),
            "place_id": result.get("place_id"),
            "location_type": result.get("geometry", {}).get("location_type"),
            "types": result.get("types", []),
        }
    
    async def reverse_geocode(self, latitude: float, longitude: float) -> dict:
        """Convert coordinates to a human-readable address.
        
        Args:
            latitude: Latitude coordinate
            longitude: Longitude coordinate
        
        Returns:
            Dictionary with address information.
        """
        url = "https://maps.googleapis.com/maps/api/geocode/json"
        
        params = {
            "latlng": f"{latitude},{longitude}",
            "key": self.api_key,
        }
        
        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as e:
            raise Exception(f"Geocoding API error: {e.response.status_code} - {e.response.text}")
        except httpx.RequestError as e:
            raise Exception(f"Request failed: {str(e)}")
        
        if data.get("status") != "OK":
            error_msg = data.get("error_message", data.get("status", "No results found"))
            raise Exception(f"Reverse geocoding error: {error_msg}")
        
        results = data.get("results", [])
        if not results:
            raise Exception("No address found for these coordinates")
        
        # Get different address levels
        addresses = []
        for result in results[:3]:
            addresses.append({
                "formatted_address": result.get("formatted_address"),
                "types": result.get("types", []),
            })
        
        return {
            "latitude": latitude,
            "longitude": longitude,
            "formatted_address": results[0].get("formatted_address"),
            "place_id": results[0].get("place_id"),
            "address_components": addresses,
        }
    
    async def close(self):
        """Close the HTTP client."""
        await self.client.aclose()

