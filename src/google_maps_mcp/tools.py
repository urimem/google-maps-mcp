"""MCP tools for Google Maps search."""

from typing import Optional
from google_maps_mcp.client import GoogleMapsClient


class GoogleMapsTools:
    """MCP tools wrapper for Google Maps."""
    
    def __init__(self):
        """Initialize the tools with a Google Maps client."""
        self.client = GoogleMapsClient()
    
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
        """Search Google Maps for places based on a text query.

        This tool searches for businesses, locations, and points of interest
        using Google Maps Places API. It returns detailed information including
        contact details, ratings, opening hours, and location data.

        Args:
            query: Search query like "coffee in San Francisco" or
                   "pizza restaurants in New York City". Can include location
                   and business type.
            max_results: Number of results to return (1-20). Default is 10.
            origin_latitude, origin_longitude: Optional, pass both or neither.
                   The user's position. Pass them whenever you know where the
                   user is: results are biased to a 50 km area around it
                   (unless the query names a place) and each place gets
                   distance_km (straight line from the origin). Google's
                   relevance order is kept.
            travel_times: Needs the origin. Set True to also get, per place,
                   travel_minutes (live traffic for driving), road_km and
                   directions_url, plus a top-level travel block
                   (mode, traffic, available, missing, error). A place Google
                   can't route to has null travel fields.
            travel_mode: Only with travel_times. "driving" (default),
                   "walking", "bicycling" or "two_wheeler". "transit" is not
                   supported.
            traffic: Only with travel_times and "driving"/"two_wheeler".
                   "aware" (default, live traffic), "optimal" or "off".

        Returns:
            Dictionary containing:
            - query: The original search query
            - total_results: Number of places found
            - places: List of place dictionaries with:
              - place_id: Unique Google Places ID
              - name: Business/place name
              - address: Full formatted address
              - phone: International phone number (if available)
              - phone_local: Local phone number (if available)
              - website: Website URL (if available)
              - google_maps_url: Direct link to Google Maps
              - rating: Average rating (0-5)
              - reviews_count: Number of reviews
              - price_level: Price level indicator
              - business_status: Operating status (OPERATIONAL, CLOSED_TEMPORARILY, etc.)
              - types: List of place types (e.g., ["cafe", "coffee_shop"])
              - latitude: Latitude coordinate
              - longitude: Longitude coordinate
              - is_open_now: Whether currently open (if hours available)
              - opening_hours: List of weekday hour descriptions
              - distance_km: Only with an origin
              - travel_minutes, road_km, directions_url: Only with travel_times
            - origin: Only with an origin
            - travel: Only with travel_times

        Example:
            search_places("coffee in San Francisco", max_results=5)
            search_places("maternité urgences obstétricales",
                          origin_latitude=48.8810, origin_longitude=2.3561,
                          travel_times=True)
        """
        return await self.client.search_places(
            query, max_results,
            origin_latitude=origin_latitude, origin_longitude=origin_longitude,
            travel_times=travel_times, travel_mode=travel_mode, traffic=traffic,
        )
    
    async def get_place_details(self, place_id: str) -> dict:
        """Get detailed information about a specific place by its Google Place ID.
        
        Use this to get more details about a place after finding it with search_places.
        Returns additional info like reviews, amenities, and editorial summaries.
        
        Args:
            place_id: Google Place ID (starts with "places/" or just the ID)
        
        Returns:
            Dictionary with detailed place information including:
            - Basic info: name, address, phone, website, rating
            - Reviews: Top 5 user reviews with ratings and text
            - Amenities: delivery, dine_in, takeout, outdoor_seating, etc.
            - Opening hours and business status
        """
        return await self.client.get_place_details(place_id)
    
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

        Use this when you have GPS coordinates and want to find places nearby.
        Great for "find restaurants near me" type queries. Every place has
        distance_km (straight line from the center).

        Args:
            latitude: Latitude of the center point (e.g., 42.4531)
            longitude: Longitude of the center point (e.g., 18.5375)
            radius_meters: Search radius in meters (default 1000, max 50000)
            place_type: Optional type filter like "restaurant", "cafe", "hotel",
                       "gas_station", "pharmacy", "hospital", etc.
            max_results: Number of results to return (1-20). Default 10.
            rank: How to order results.
                  - "popularity" (default): Google's popularity ranking. Best
                    for finding the main/well-known places (e.g. major
                    hospitals).
                  - "distance": nearest places first (straight line). Use for
                    "closest X" queries; with popularity the nearest place can
                    be missing from the at most 20 results.
                  - "travel_time": the nearest places, each with live travel
                    time from the center, fastest first (implies
                    travel_times=True) and adds top-level sorted_by. If
                    Google can't compute travel times, results are sorted by
                    distance_km and travel.available is false.
            travel_mode: Only used when travel times are requested, ignored
                  otherwise. "driving" (default), "walking", "bicycling" or
                  "two_wheeler". "transit" is not supported.
            traffic: Only used when travel times are requested with
                  travel_mode "driving" or "two_wheeler", ignored otherwise.
                  "aware" (default, live traffic), "optimal" (more accurate,
                  slower) or "off".
            travel_times: Set True to get travel times while keeping the rank
                  order, e.g. rank="popularity", travel_times=True for the
                  main places with travel time. Adds per place
                  travel_minutes, road_km and directions_url, plus a
                  top-level travel block (mode, traffic, available, missing,
                  error). A place Google can't route to has null travel
                  fields.

        Returns:
            Dictionary with center point, radius, and list of nearby places.

        Example:
            search_nearby(42.4531, 18.5375, radius_meters=500, place_type="cafe")
            search_nearby(42.4531, 18.5375, place_type="pharmacy", rank="distance")
            search_nearby(41.9028, 12.4964, radius_meters=5000,
                          place_type="hospital", rank="travel_time")
            search_nearby(41.8956, 12.4823, radius_meters=5000,
                          place_type="hospital", travel_times=True)
        """
        return await self.client.search_nearby(
            latitude, longitude, radius_meters, place_type, max_results,
            rank=rank, travel_mode=travel_mode, traffic=traffic,
            travel_times=travel_times,
        )
    
    async def get_directions(
        self,
        origin: str,
        destination: str,
        mode: str = "driving"
    ) -> dict:
        """Get directions and route between two locations.
        
        Returns step-by-step directions with distance and duration.
        
        Args:
            origin: Starting point - can be address or "lat,lng" coordinates
            destination: End point - can be address or "lat,lng" coordinates  
            mode: Travel mode - "driving" (default), "walking", "bicycling", or "transit"
        
        Returns:
            Dictionary with route information including:
            - Total distance and duration
            - Step-by-step navigation instructions
            - Traffic duration (for driving)
            - Route warnings
        
        Example:
            get_directions("Union Square, San Francisco", "Ferry Building, San Francisco", mode="walking")
        """
        return await self.client.get_directions(origin, destination, mode)
    
    async def geocode(self, address: str) -> dict:
        """Convert an address or place description to coordinates.
        
        Use this when a user describes their location and you need coordinates
        for search_nearby or other location-based operations.
        
        Args:
            address: Address, place name, landmark, or location description.
                    Examples: "Ferry Building San Francisco", "Eiffel Tower Paris",
                    "Times Square New York", "123 Main St, New York"
        
        Returns:
            Dictionary with:
            - formatted_address: The official address Google found
            - latitude: Latitude coordinate
            - longitude: Longitude coordinate
            - place_id: Google Place ID for this location
        """
        return await self.client.geocode(address)
    
    async def reverse_geocode(self, latitude: float, longitude: float) -> dict:
        """Convert coordinates to a human-readable address.
        
        Use this when you have coordinates and need to know the address.
        
        Args:
            latitude: Latitude coordinate
            longitude: Longitude coordinate
        
        Returns:
            Dictionary with formatted address and location details.
        """
        return await self.client.reverse_geocode(latitude, longitude)
    
    async def close(self):
        """Close the underlying HTTP client."""
        await self.client.close()

