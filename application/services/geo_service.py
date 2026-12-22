from __future__ import annotations

import json
import math
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_AUTOCOMPLETE_RADIUS_METERS = 10_000.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 10.0
FALLBACK_AVERAGE_SPEED_KPH = 28.0
ROUTE_PROVIDER_GOOGLE = "google_routes"
ROUTE_PROVIDER_FALLBACK = "fallback_haversine"
MONEY_QUANT = Decimal("0.01")

LOCAL_PRESET_PLACES: tuple[dict[str, Any], ...] = (
    {
        "place_id": "preset:c1",
        "name": "Plaza Bolívar de Trujillo",
        "formatted_address": "Centro, Trujillo, Estado Trujillo, Venezuela",
        "short_formatted_address": "Centro, Trujillo",
        "latitude": 9.3665,
        "longitude": -70.4368,
    },
    {
        "place_id": "preset:c2",
        "name": "Terminal de Pasajeros de Trujillo",
        "formatted_address": "La Plazuela, Trujillo, Estado Trujillo, Venezuela",
        "short_formatted_address": "La Plazuela, Trujillo",
        "latitude": 9.3738,
        "longitude": -70.4325,
    },
    {
        "place_id": "preset:c3",
        "name": "Hospital José Gregorio Hernández",
        "formatted_address": "Av. Mendoza, Trujillo, Estado Trujillo, Venezuela",
        "short_formatted_address": "Av. Mendoza, Trujillo",
        "latitude": 9.3645,
        "longitude": -70.4401,
    },
    {
        "place_id": "preset:c4",
        "name": "Monumento a la Virgen de la Paz",
        "formatted_address": "Peña de la Virgen, Trujillo, Estado Trujillo, Venezuela",
        "short_formatted_address": "Peña de la Virgen, Trujillo",
        "latitude": 9.3469,
        "longitude": -70.4533,
    },
    {
        "place_id": "preset:c5",
        "name": "Valera Centro",
        "formatted_address": "Av. Bolívar, Valera, Estado Trujillo, Venezuela",
        "short_formatted_address": "Av. Bolívar, Valera",
        "latitude": 9.3177,
        "longitude": -70.6036,
    },
    {
        "place_id": "preset:c6",
        "name": "Terminal de Pasajeros de Valera",
        "formatted_address": "Las Acacias, Valera, Estado Trujillo, Venezuela",
        "short_formatted_address": "Las Acacias, Valera",
        "latitude": 9.3228,
        "longitude": -70.6105,
    },
    {
        "place_id": "preset:c7",
        "name": "C.C. Plaza Valera",
        "formatted_address": "Av. Bolívar, Valera, Estado Trujillo, Venezuela",
        "short_formatted_address": "Valera, Trujillo",
        "latitude": 9.3149,
        "longitude": -70.6085,
    },
    {
        "place_id": "preset:c8",
        "name": "Boconó Centro",
        "formatted_address": "Plaza Bolívar, Boconó, Estado Trujillo, Venezuela",
        "short_formatted_address": "Boconó, Trujillo",
        "latitude": 9.2535,
        "longitude": -70.2512,
    },
)

DEFAULT_COVERAGE_ZONES: tuple[dict[str, Any], ...] = (
    {
        "zone_id": "trujillo_capital",
        "name": "Trujillo Capital",
        "center_lat": 9.3665,
        "center_lng": -70.4368,
        "radius_meters": 6000,
    },
    {
        "zone_id": "valera",
        "name": "Valera y Carvajal",
        "center_lat": 9.3177,
        "center_lng": -70.6036,
        "radius_meters": 8000,
    },
    {
        "zone_id": "pampan",
        "name": "Pampán y Pampanito",
        "center_lat": 9.4420,
        "center_lng": -70.4780,
        "radius_meters": 5000,
    },
    {
        "zone_id": "bocono",
        "name": "Boconó",
        "center_lat": 9.2535,
        "center_lng": -70.2512,
        "radius_meters": 5000,
    },
    {
        "zone_id": "sabana_de_mendoza",
        "name": "Sabana de Mendoza",
        "center_lat": 9.4367,
        "center_lng": -70.7717,
        "radius_meters": 5000,
    },
    {
        "zone_id": "merida_metropolitana",
        "name": "Mérida Metropolitana",
        "center_lat": 8.5921,
        "center_lng": -71.1439,
        "radius_meters": 15000,
    },
    {
        "zone_id": "merida_metropolitana",
        "name": "Mérida Metropolitana",
        "center_lat": 8.5921,
        "center_lng": -71.1439,
        "radius_meters": 15000,
    },
)


class GeoServiceError(Exception):
    """Base geo service error."""


class CoverageValidationError(GeoServiceError):
    """Raised when a location falls outside the configured service coverage."""


@dataclass(frozen=True)
class CoverageZone:
    zone_id: str
    name: str
    center_lat: float
    center_lng: float
    radius_meters: float


def estimate_service_fare_usd(
    *,
    distance_meters: int,
    duration_seconds: int,
    base_usd: Decimal,
    per_km_usd: Decimal,
    per_minute_usd: Decimal,
    min_usd: Decimal,
    surge_multiplier: Decimal,
) -> Decimal:
    distance_km = Decimal(str(max(distance_meters, 0))) / Decimal("1000")
    duration_minutes = Decimal(str(max(duration_seconds, 0))) / Decimal("60")
    raw = (
        base_usd
        + (distance_km * per_km_usd)
        + (duration_minutes * per_minute_usd)
    ) * surge_multiplier
    fare = raw if raw >= min_usd else min_usd
    return fare.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def estimate_fallback_duration_seconds(distance_meters: int) -> int:
    meters_per_second = (FALLBACK_AVERAGE_SPEED_KPH * 1000) / 3600
    return max(180, int(round(distance_meters / meters_per_second)))


def _parse_duration_seconds(value: str | None) -> int:
    if not value:
        return 0
    match = re.fullmatch(r"(?P<seconds>\d+(?:\.\d+)?)s", value)
    if not match:
        return 0
    return int(round(float(match.group("seconds"))))


def _haversine_meters(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> int:
    earth_radius_m = 6_371_000
    lat1_rad = math.radians(lat1)
    lon1_rad = math.radians(lon1)
    lat2_rad = math.radians(lat2)
    lon2_rad = math.radians(lon2)
    d_lat = lat2_rad - lat1_rad
    d_lon = lon2_rad - lon1_rad
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(d_lon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))
    return int(round(earth_radius_m * c))


def _decode_polyline(encoded_polyline: str) -> list[dict[str, float]]:
    coordinates: list[dict[str, float]] = []
    index = 0
    latitude = 0
    longitude = 0

    while index < len(encoded_polyline):
        shift = 0
        result = 0
        while True:
            byte = ord(encoded_polyline[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        delta_lat = ~(result >> 1) if result & 1 else result >> 1
        latitude += delta_lat

        shift = 0
        result = 0
        while True:
            byte = ord(encoded_polyline[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        delta_lng = ~(result >> 1) if result & 1 else result >> 1
        longitude += delta_lng

        coordinates.append(
            {
                "latitude": latitude / 1e5,
                "longitude": longitude / 1e5,
            }
        )

    return coordinates


def _build_waypoint(latitude: float, longitude: float) -> dict[str, Any]:
    return {
        "location": {
            "latLng": {
                "latitude": latitude,
                "longitude": longitude,
            }
        }
    }


def _load_coverage_zones() -> list[CoverageZone]:
    raw_value = os.environ.get("SERVICE_COVERAGE_ZONES_JSON", "").strip()
    if not raw_value:
        payload = DEFAULT_COVERAGE_ZONES
    else:
        try:
            payload = json.loads(raw_value)
        except json.JSONDecodeError as exc:
            raise GeoServiceError("SERVICE_COVERAGE_ZONES_JSON inválido") from exc

    zones: list[CoverageZone] = []
    for item in payload:
        zones.append(
            CoverageZone(
                zone_id=str(item["zone_id"]),
                name=str(item["name"]),
                center_lat=float(item["center_lat"]),
                center_lng=float(item["center_lng"]),
                radius_meters=float(item["radius_meters"]),
            )
        )
    return zones


def _preset_place_by_id(place_id: str) -> dict[str, Any] | None:
    for place in LOCAL_PRESET_PLACES:
        if place["place_id"] == place_id:
            return place
    return None


def _preset_autocomplete(query: str) -> list[dict[str, Any]]:
    normalized = query.strip().lower()
    if not normalized:
        return []

    results: list[dict[str, Any]] = []
    for place in LOCAL_PRESET_PLACES:
        haystack = f"{place['name']} {place['formatted_address']}".lower()
        if normalized in haystack:
            results.append(
                {
                    "place_id": place["place_id"],
                    "primary_text": place["name"],
                    "secondary_text": place["short_formatted_address"],
                    "full_text": f"{place['name']}, {place['formatted_address']}",
                    "source": "preset",
                }
            )
    return results


class GeoService:
    def __init__(
        self,
        *,
        maps_api_key: str | None = None,
        coverage_zones: list[CoverageZone] | None = None,
    ) -> None:
        self.maps_api_key = (
            maps_api_key
            or os.environ.get("GOOGLE_MAPS_API_KEY")
            or os.environ.get("GOOGLE_MAPS_SERVER_KEY")
            or ""
        ).strip()
        self.coverage_zones = coverage_zones or _load_coverage_zones()
        self.timeout = float(
            os.environ.get(
                "GOOGLE_MAPS_TIMEOUT_SECONDS",
                str(DEFAULT_REQUEST_TIMEOUT_SECONDS),
            )
        )

    @property
    def google_enabled(self) -> bool:
        return bool(self.maps_api_key)

    async def autocomplete_places(
        self,
        *,
        input_text: str,
        latitude: float | None = None,
        longitude: float | None = None,
        session_token: str | None = None,
    ) -> list[dict[str, Any]]:
        preset_results = _preset_autocomplete(input_text)
        if not self.google_enabled:
            return preset_results[:8]

        body: dict[str, Any] = {
            "input": input_text,
            "includedRegionCodes": ["ve"],
            "languageCode": "es",
            "regionCode": "VE",
        }
        if session_token:
            body["sessionToken"] = session_token
        if latitude is not None and longitude is not None:
            body["locationBias"] = {
                "circle": {
                    "center": {
                        "latitude": latitude,
                        "longitude": longitude,
                    },
                    "radius": DEFAULT_AUTOCOMPLETE_RADIUS_METERS,
                }
            }

        try:
            data = await self._google_request(
                method="POST",
                url="https://places.googleapis.com/v1/places:autocomplete",
                json_body=body,
            )
        except GeoServiceError:
            return preset_results[:8]

        suggestions: list[dict[str, Any]] = []
        seen_ids = {item["place_id"] for item in preset_results}

        for suggestion in data.get("suggestions", []):
            prediction = suggestion.get("placePrediction") or {}
            place_id = prediction.get("placeId") or ""
            if not place_id or place_id in seen_ids:
                continue
            structured = prediction.get("structuredFormat") or {}
            primary_text = (
                (structured.get("mainText") or {}).get("text")
                or (prediction.get("text") or {}).get("text")
                or ""
            )
            secondary_text = (structured.get("secondaryText") or {}).get("text") or ""
            full_text = (prediction.get("text") or {}).get("text") or primary_text
            suggestions.append(
                {
                    "place_id": place_id,
                    "primary_text": primary_text,
                    "secondary_text": secondary_text,
                    "full_text": full_text,
                    "source": "google",
                }
            )
            seen_ids.add(place_id)

        return [*preset_results, *suggestions][:8]

    async def get_place_details(
        self,
        *,
        place_id: str,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        preset = _preset_place_by_id(place_id)
        if preset:
            return {
                "place_id": preset["place_id"],
                "name": preset["name"],
                "address": preset["formatted_address"],
                "short_address": preset["short_formatted_address"],
                "latitude": preset["latitude"],
                "longitude": preset["longitude"],
                "source": "preset",
            }

        if not self.google_enabled:
            raise GeoServiceError("Google Maps Platform no está configurado")

        params: dict[str, Any] = {
            "languageCode": "es",
            "regionCode": "VE",
        }
        if session_token:
            params["sessionToken"] = session_token

        data = await self._google_request(
            method="GET",
            url=f"https://places.googleapis.com/v1/places/{quote(place_id, safe='')}",
            params=params,
            extra_headers={
                "X-Goog-FieldMask": "id,displayName,formattedAddress,shortFormattedAddress,location",
            },
        )
        return {
            "place_id": data.get("id") or place_id,
            "name": (data.get("displayName") or {}).get("text") or data.get("formattedAddress") or "Lugar",
            "address": data.get("formattedAddress") or "",
            "short_address": data.get("shortFormattedAddress") or data.get("formattedAddress") or "",
            "latitude": ((data.get("location") or {}).get("latitude")),
            "longitude": ((data.get("location") or {}).get("longitude")),
            "source": "google",
        }

    async def quote_route(
        self,
        *,
        origin_lat: float,
        origin_lng: float,
        destination_lat: float,
        destination_lng: float,
        base_usd: Decimal,
        per_km_usd: Decimal,
        per_minute_usd: Decimal,
        min_usd: Decimal,
        surge_multiplier: Decimal,
    ) -> dict[str, Any]:
        coverage = self.validate_coverage(latitude=origin_lat, longitude=origin_lng)
        route_data = await self.get_route_metrics(
            origin_lat=origin_lat,
            origin_lng=origin_lng,
            destination_lat=destination_lat,
            destination_lng=destination_lng,
        )

        estimated_fare = estimate_service_fare_usd(
            distance_meters=route_data["distance_meters"],
            duration_seconds=route_data["duration_seconds"],
            base_usd=base_usd,
            per_km_usd=per_km_usd,
            per_minute_usd=per_minute_usd,
            min_usd=min_usd,
            surge_multiplier=surge_multiplier,
        )

        return {
            "quote": {
                "provider": route_data["provider"],
                "distance_meters": route_data["distance_meters"],
                "duration_seconds": route_data["duration_seconds"],
                "estimated_fare": float(estimated_fare),
                "polyline": route_data["polyline"],
                "route_coordinates": route_data["route_coordinates"],
            },
            "coverage": coverage,
        }

    async def get_route_metrics(
        self,
        *,
        origin_lat: float,
        origin_lng: float,
        destination_lat: float,
        destination_lng: float,
    ) -> dict[str, Any]:
        return await self._compute_route_with_fallback(
            origin_lat=origin_lat,
            origin_lng=origin_lng,
            destination_lat=destination_lat,
            destination_lng=destination_lng,
        )

    async def rank_driver_candidates(
        self,
        *,
        available_drivers: list[Any],
        pickup_lat: float,
        pickup_lng: float,
        excluded_driver_ids: set[uuid.UUID],
    ) -> list[dict[str, Any]]:
        filtered_drivers = [
            driver
            for driver in available_drivers
            if driver.driver_id not in excluded_driver_ids
            and driver.current_lat is not None
            and driver.current_lon is not None
        ]
        if not filtered_drivers:
            return []

        if not self.google_enabled:
            return self._fallback_driver_ranking(
                drivers=filtered_drivers,
                pickup_lat=pickup_lat,
                pickup_lng=pickup_lng,
            )

        body = {
            "origins": [
                {
                    "waypoint": _build_waypoint(driver.current_lat, driver.current_lon),
                }
                for driver in filtered_drivers
            ],
            "destinations": [
                {
                    "waypoint": _build_waypoint(pickup_lat, pickup_lng),
                }
            ],
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_AWARE",
            "departureTime": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }

        try:
            data = await self._google_request(
                method="POST",
                url="https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix",
                json_body=body,
                extra_headers={
                    "X-Goog-FieldMask": "originIndex,destinationIndex,duration,distanceMeters,condition",
                },
            )
        except GeoServiceError:
            return self._fallback_driver_ranking(
                drivers=filtered_drivers,
                pickup_lat=pickup_lat,
                pickup_lng=pickup_lng,
            )

        ranking: list[dict[str, Any]] = []
        records = data if isinstance(data, list) else data.get("elements", [])
        for record in records:
            origin_index = record.get("originIndex")
            if origin_index is None or origin_index >= len(filtered_drivers):
                continue
            if record.get("condition") not in (None, "ROUTE_EXISTS"):
                continue
            duration_seconds = _parse_duration_seconds(record.get("duration"))
            distance_meters = int(record.get("distanceMeters") or 0)
            ranking.append(
                {
                    "driver_id": filtered_drivers[origin_index].driver_id,
                    "duration_seconds": duration_seconds,
                    "distance_meters": distance_meters,
                    "source": "google_route_matrix",
                }
            )

        if not ranking:
            return self._fallback_driver_ranking(
                drivers=filtered_drivers,
                pickup_lat=pickup_lat,
                pickup_lng=pickup_lng,
            )

        ranking.sort(
            key=lambda item: (
                item["duration_seconds"],
                item["distance_meters"],
                str(item["driver_id"]),
            )
        )
        return ranking

    def validate_coverage(self, *, latitude: float, longitude: float) -> dict[str, Any]:
        matched_zone: CoverageZone | None = None
        matched_distance = math.inf
        nearest_zone: CoverageZone | None = None
        nearest_distance = math.inf

        for zone in self.coverage_zones:
            distance = _haversine_meters(
                latitude,
                longitude,
                zone.center_lat,
                zone.center_lng,
            )
            if distance < nearest_distance:
                nearest_zone = zone
                nearest_distance = distance
            if distance <= zone.radius_meters and distance < matched_distance:
                matched_zone = zone
                matched_distance = distance

        if matched_zone:
            return {
                "is_covered": True,
                "zone_id": matched_zone.zone_id,
                "zone_name": matched_zone.name,
                "distance_to_zone_center_meters": int(round(matched_distance)),
                "nearest_zone_id": matched_zone.zone_id,
                "nearest_zone_name": matched_zone.name,
                "distance_to_nearest_zone_meters": 0,
            }

        distance_to_nearest_zone = None
        if nearest_zone is not None:
            distance_to_nearest_zone = max(
                0,
                int(round(nearest_distance - nearest_zone.radius_meters)),
            )

        return {
            "is_covered": False,
            "zone_id": None,
            "zone_name": None,
            "distance_to_zone_center_meters": None,
            "nearest_zone_id": nearest_zone.zone_id if nearest_zone else None,
            "nearest_zone_name": nearest_zone.name if nearest_zone else None,
            "distance_to_nearest_zone_meters": distance_to_nearest_zone,
        }

    async def _compute_route_with_fallback(
        self,
        *,
        origin_lat: float,
        origin_lng: float,
        destination_lat: float,
        destination_lng: float,
    ) -> dict[str, Any]:
        if self.google_enabled:
            try:
                data = await self._google_request(
                    method="POST",
                    url="https://routes.googleapis.com/directions/v2:computeRoutes",
                    json_body={
                        "origin": _build_waypoint(origin_lat, origin_lng),
                        "destination": _build_waypoint(destination_lat, destination_lng),
                        "travelMode": "DRIVE",
                        "routingPreference": "TRAFFIC_AWARE",
                        "polylineQuality": "OVERVIEW",
                        "polylineEncoding": "ENCODED_POLYLINE",
                        "languageCode": "es",
                        "regionCode": "VE",
                        "units": "METRIC",
                    },
                    extra_headers={
                        "X-Goog-FieldMask": "routes.duration,routes.distanceMeters,routes.polyline.encodedPolyline",
                    },
                )
                routes = data.get("routes") or []
                if routes:
                    route = routes[0]
                    encoded_polyline = (((route.get("polyline") or {}).get("encodedPolyline")) or "")
                    route_coordinates = (
                        _decode_polyline(encoded_polyline)
                        if encoded_polyline
                        else [
                            {"latitude": origin_lat, "longitude": origin_lng},
                            {"latitude": destination_lat, "longitude": destination_lng},
                        ]
                    )
                    return {
                        "provider": ROUTE_PROVIDER_GOOGLE,
                        "distance_meters": int(route.get("distanceMeters") or 0),
                        "duration_seconds": _parse_duration_seconds(route.get("duration")),
                        "polyline": encoded_polyline or None,
                        "route_coordinates": route_coordinates,
                    }
            except GeoServiceError:
                pass

        distance_meters = _haversine_meters(
            origin_lat,
            origin_lng,
            destination_lat,
            destination_lng,
        )
        return {
            "provider": ROUTE_PROVIDER_FALLBACK,
            "distance_meters": distance_meters,
            "duration_seconds": estimate_fallback_duration_seconds(distance_meters),
            "polyline": None,
            "route_coordinates": [
                {"latitude": origin_lat, "longitude": origin_lng},
                {"latitude": destination_lat, "longitude": destination_lng},
            ],
        }

    def _fallback_driver_ranking(
        self,
        *,
        drivers: list[Any],
        pickup_lat: float,
        pickup_lng: float,
    ) -> list[dict[str, Any]]:
        ranking = []
        for driver in drivers:
            distance_meters = _haversine_meters(
                pickup_lat,
                pickup_lng,
                driver.current_lat,
                driver.current_lon,
            )
            ranking.append(
                {
                    "driver_id": driver.driver_id,
                    "distance_meters": distance_meters,
                    "duration_seconds": estimate_fallback_duration_seconds(distance_meters),
                    "source": ROUTE_PROVIDER_FALLBACK,
                }
            )

        ranking.sort(
            key=lambda item: (
                item["duration_seconds"],
                item["distance_meters"],
                str(item["driver_id"]),
            )
        )
        return ranking

    async def _google_request(
        self,
        *,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | list[Any]:
        if not self.google_enabled:
            raise GeoServiceError("Google Maps Platform no está configurado")

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.maps_api_key,
        }
        if extra_headers:
            headers.update(extra_headers)

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.request(
                    method=method,
                    url=url,
                    params=params,
                    headers=headers,
                    json=json_body,
                )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise GeoServiceError("No se pudo consultar Google Maps Platform") from exc
