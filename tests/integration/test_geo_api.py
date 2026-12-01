from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from application.services.geo_service import GeoServiceError
from routes.geo_routes import get_geo_service, router as geo_router
from utils.auth import get_current_user

pytestmark = pytest.mark.asyncio


@pytest.fixture
def geo_user_context() -> dict[str, str]:
    return {
        "user_id": "00000000-0000-0000-0000-000000000201",
        "role": "cliente",
    }


@pytest.fixture
def geo_test_app(geo_user_context: dict[str, str]) -> FastAPI:
    app = FastAPI()
    app.include_router(geo_router, prefix="/api")

    async def _current_user_override() -> dict[str, str]:
        return geo_user_context

    app.dependency_overrides[get_current_user] = _current_user_override
    return app


@pytest.fixture
def override_geo_service(geo_test_app: FastAPI) -> Callable[[Any], None]:
    def _override(service: Any) -> None:
        geo_test_app.dependency_overrides[get_geo_service] = lambda: service

    return _override


@pytest_asyncio.fixture
async def geo_client(geo_test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=geo_test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    geo_test_app.dependency_overrides.clear()


async def test_quote_route_returns_backend_quote_contract(
    geo_client: AsyncClient,
    override_geo_service: Callable[[Any], None],
) -> None:
    geo_service = AsyncMock()
    geo_service.quote_route.return_value = {
        "quote": {
            "provider": "google_routes",
            "distance_meters": 3200,
            "duration_seconds": 540,
            "estimated_fare": 3.82,
            "polyline": "encoded-route",
            "route_coordinates": [
                {"latitude": 8.59, "longitude": -71.14},
                {"latitude": 8.61, "longitude": -71.13},
            ],
        },
        "coverage": {
            "is_covered": True,
            "zone_id": "merida_centro",
            "zone_name": "Centro de Mérida",
        },
    }
    override_geo_service(geo_service)

    response = await geo_client.post(
        "/api/geo/quote",
        json={
            "service_type": "ride",
            "origin": {
                "latitude": 8.59,
                "longitude": -71.14,
                "place_id": "pickup-001",
                "address": "Centro",
            },
            "destination": {
                "latitude": 8.61,
                "longitude": -71.13,
                "place_id": "dropoff-001",
                "address": "Terminal",
            },
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["quote"]["provider"] == "google_routes"
    assert payload["quote"]["distance_meters"] == 3200
    assert payload["coverage"]["zone_id"] == "merida_centro"

    quote_call = geo_service.quote_route.await_args
    assert quote_call.kwargs["origin_lat"] == 8.59
    assert quote_call.kwargs["origin_lng"] == -71.14
    assert quote_call.kwargs["destination_lat"] == 8.61
    assert quote_call.kwargs["destination_lng"] == -71.13
    assert quote_call.kwargs["base_usd"] == Decimal("1.50")
    assert quote_call.kwargs["per_km_usd"] == Decimal("0.50")
    assert quote_call.kwargs["per_minute_usd"] == Decimal("0.08")
    assert quote_call.kwargs["min_usd"] == Decimal("2.00")
    assert quote_call.kwargs["surge_multiplier"] == Decimal("1.00")


async def test_place_details_maps_geo_service_errors_to_503(
    geo_client: AsyncClient,
    override_geo_service: Callable[[Any], None],
) -> None:
    geo_service = AsyncMock()
    geo_service.get_place_details.side_effect = GeoServiceError(
        "No se pudo consultar Google Maps Platform"
    )
    override_geo_service(geo_service)

    response = await geo_client.post(
        "/api/geo/place-details",
        json={
            "place_id": "pickup-001",
            "session_token": "session-001",
        },
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "No se pudo consultar Google Maps Platform"
