"""
Geography: the service area, popular places and route distance/time.

Routing has two modes (setting ROUTER):
  "estimate" (default) – straight-line distance × a road factor, and an
                         average speed. Works offline, good enough for a quote.
  "osrm"               – real road distance from an OSRM server (OSRM_URL).
                         Falls back to the estimate if the server does not answer.
"""

import math
from dataclasses import dataclass

import httpx

from .config import get_settings

# Västernorrland county, roughly (south-west and north-east corners)
SERVICE_AREA = {"min_lat": 62.0, "max_lat": 63.9, "min_lon": 15.5, "max_lon": 19.4}

# Popular pickup and drop-off places. Coordinates are approximate.
PLACES = [
    {"name": "Sundsvall centrum, Stora torget", "lat": 62.3912, "lon": 17.3069},
    {"name": "Sundsvall C (resecentrum)", "lat": 62.3870, "lon": 17.3120},
    {"name": "Sundsvall-Timrå flygplats (Midlanda)", "lat": 62.5281, "lon": 17.4439},
    {"name": "Sundsvalls sjukhus", "lat": 62.4055, "lon": 17.2825},
    {"name": "Birsta handelsområde", "lat": 62.4500, "lon": 17.3290},
    {"name": "Mittuniversitetet, Sundsvall", "lat": 62.3925, "lon": 17.2850},
    {"name": "Timrå centrum", "lat": 62.4870, "lon": 17.3256},
    {"name": "Kvissleby", "lat": 62.2950, "lon": 17.3700},
    {"name": "Härnösand centrum", "lat": 62.6323, "lon": 17.9379},
    {"name": "Kramfors centrum", "lat": 62.9310, "lon": 17.7766},
    {"name": "Sollefteå centrum", "lat": 63.1667, "lon": 17.2667},
    {"name": "Örnsköldsvik centrum", "lat": 63.2909, "lon": 18.7153},
]

ROAD_FACTOR = 1.3          # roads are about 30 % longer than a straight line
CITY_KM = 5                # the first km are driven at city speed
CITY_SPEED_KMH = 32
ROAD_SPEED_KMH = 72


@dataclass
class Route:
    distance_m: int
    duration_s: int
    source: str            # "estimate" or "osrm"


def in_service_area(lat: float, lon: float) -> bool:
    a = SERVICE_AREA
    return a["min_lat"] <= lat <= a["max_lat"] and a["min_lon"] <= lon <= a["max_lon"]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance in metres between two points on the Earth."""
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def estimate_route(lat1: float, lon1: float, lat2: float, lon2: float) -> Route:
    km = haversine_m(lat1, lon1, lat2, lon2) * ROAD_FACTOR / 1000
    city_km = min(km, CITY_KM)
    road_km = max(0.0, km - CITY_KM)
    hours = city_km / CITY_SPEED_KMH + road_km / ROAD_SPEED_KMH
    return Route(distance_m=round(km * 1000), duration_s=max(60, round(hours * 3600)), source="estimate")


def osrm_route(lat1: float, lon1: float, lat2: float, lon2: float, base_url: str) -> Route:
    url = f"{base_url.rstrip('/')}/route/v1/driving/{lon1},{lat1};{lon2},{lat2}"
    response = httpx.get(url, params={"overview": "false"}, timeout=4)
    response.raise_for_status()
    best = response.json()["routes"][0]
    return Route(distance_m=round(best["distance"]), duration_s=round(best["duration"]), source="osrm")


def route(lat1: float, lon1: float, lat2: float, lon2: float) -> Route:
    settings = get_settings()
    if settings.router == "osrm" and settings.osrm_url:
        try:
            return osrm_route(lat1, lon1, lat2, lon2, settings.osrm_url)
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            pass   # the quote must still work if the routing server is down
    return estimate_route(lat1, lon1, lat2, lon2)
