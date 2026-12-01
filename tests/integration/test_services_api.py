from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from routes.service_routes import get_mobility_service, router as service_router
from utils.auth import get_current_user, require_admin_mfa, require_subscription

pytestmark = pytest.mark.asyncio


@pytest.fixture
def services_user_context() -> dict[str, str]:
    return {
        "user_id": "00000000-0000-0000-0000-000000000201",
        "role": "cliente",
    }


@pytest.fixture
def services_test_app(services_user_context: dict[str, str]) -> FastAPI:
    app = FastAPI()
    app.include_router(service_router, prefix="/api")

    async def _current_user_override() -> dict[str, str]:
        return services_user_context

    app.dependency_overrides[get_current_user] = _current_user_override
    app.dependency_overrides[require_subscription] = _current_user_override
    app.dependency_overrides[require_admin_mfa] = _current_user_override
    return app


@pytest.fixture
def override_mobility_service(services_test_app: FastAPI) -> Callable[[Any], None]:
    def _override(service: Any) -> None:
        services_test_app.dependency_overrides[get_mobility_service] = lambda: service

    return _override


@pytest_asyncio.fixture
async def services_client(services_test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=services_test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    services_test_app.dependency_overrides.clear()


async def test_request_service_requires_origin_and_destination_coordinates(
    services_client: AsyncClient,
    override_mobility_service: Callable[[Any], None],
) -> None:
    mobility_service = AsyncMock()
    override_mobility_service(mobility_service)

    response = await services_client.post(
        "/api/services/request",
        json={
            "service_type": "ride",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "estimated_fare": 8.5,
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Ubicación de origen/destino requerida"
    mobility_service.request_service.assert_not_called()


async def test_request_service_returns_contract_payload_with_hold_and_assignments(
    services_client: AsyncClient,
    override_mobility_service: Callable[[Any], None],
) -> None:
    mobility_service = AsyncMock()
    mobility_service.request_service.return_value = {
        "service": {
            "service_id": "service-001",
            "client_id": "00000000-0000-0000-0000-000000000201",
            "driver_id": None,
            "status": "solicitado",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "dropoff_lat": 8.61,
            "dropoff_lng": -71.13,
            "estimated_fare": 8.5,
            "fare": 0.0,
            "created_at": None,
            "started_at": None,
            "completed_at": None,
            "cancellation_reason": None,
        },
        "hold": {"hold_id": "hold-001", "status": "active"},
        "assignments": [
            {
                "assignment_id": "assignment-001",
                "service_id": "service-001",
                "driver_id": "00000000-0000-0000-0000-000000000202",
                "status": "pendiente",
            }
        ],
    }
    override_mobility_service(mobility_service)

    response = await services_client.post(
        "/api/services/request",
        json={
            "service_type": "ride",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "dropoff_lat": 8.61,
            "dropoff_lng": -71.13,
            "pickup_address": "Centro",
            "dropoff_address": "Terminal",
            "pickup_reference": "Frente a la farmacia",
            "pickup_pin_confirmed": True,
            "estimated_fare": 8.5,
            "payment_method": "wallet",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["service_id"] == "service-001"
    assert payload["client_id"] == "00000000-0000-0000-0000-000000000201"
    assert "user_id" not in payload
    assert payload["hold"]["hold_id"] == "hold-001"
    assert payload["assignments"][0]["assignment_id"] == "assignment-001"
    mobility_service.request_service.assert_awaited_once()


async def test_request_service_rejects_missing_pickup_reference(
    services_client: AsyncClient,
    override_mobility_service: Callable[[Any], None],
) -> None:
    mobility_service = AsyncMock()
    override_mobility_service(mobility_service)

    response = await services_client.post(
        "/api/services/request",
        json={
            "service_type": "ride",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "dropoff_lat": 8.61,
            "dropoff_lng": -71.13,
            "pickup_pin_confirmed": True,
            "estimated_fare": 8.5,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Debes indicar una referencia válida para el punto de recogida"
    mobility_service.request_service.assert_not_called()


async def test_request_service_rejects_unconfirmed_pickup_pin(
    services_client: AsyncClient,
    override_mobility_service: Callable[[Any], None],
) -> None:
    mobility_service = AsyncMock()
    override_mobility_service(mobility_service)

    response = await services_client.post(
        "/api/services/request",
        json={
            "service_type": "ride",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "dropoff_lat": 8.61,
            "dropoff_lng": -71.13,
            "pickup_reference": "Frente a la farmacia",
            "pickup_pin_confirmed": False,
            "estimated_fare": 8.5,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Debes confirmar el pin del punto de recogida antes de solicitar el servicio"
    mobility_service.request_service.assert_not_called()


async def test_request_service_forwards_geo_metadata_fields(
    services_client: AsyncClient,
    override_mobility_service: Callable[[Any], None],
) -> None:
    mobility_service = AsyncMock()
    mobility_service.request_service.return_value = {
        "service": {
            "service_id": "service-geo-001",
            "client_id": "00000000-0000-0000-0000-000000000201",
            "driver_id": None,
            "status": "solicitado",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "dropoff_lat": 8.61,
            "dropoff_lng": -71.13,
            "pickup_address": "Centro",
            "dropoff_address": "Terminal",
            "pickup_place_id": "pickup-001",
            "dropoff_place_id": "dropoff-001",
            "pickup_reference": "Torre A",
            "dropoff_reference": "Frente a la plaza",
            "coverage_zone_id": "merida_centro",
            "route_distance_meters": 3200,
            "route_duration_seconds": 540,
            "route_provider": "google_routes",
            "pickup_pin_confirmed": True,
            "dropoff_pin_confirmed": False,
            "estimated_fare": 3.82,
            "fare": 0.0,
            "created_at": None,
            "started_at": None,
            "completed_at": None,
            "cancellation_reason": None,
        },
        "hold": {"hold_id": "hold-geo-001", "status": "active"},
        "assignments": [],
    }
    override_mobility_service(mobility_service)

    response = await services_client.post(
        "/api/services/request",
        json={
            "service_type": "ride",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "dropoff_lat": 8.61,
            "dropoff_lng": -71.13,
            "pickup_address": "Centro",
            "dropoff_address": "Terminal",
            "pickup_place_id": "pickup-001",
            "dropoff_place_id": "dropoff-001",
            "pickup_reference": "Torre A",
            "dropoff_reference": "Frente a la plaza",
            "coverage_zone_id": "merida_centro",
            "route_distance_meters": 3200,
            "route_duration_seconds": 540,
            "route_provider": "google_routes",
            "pickup_pin_confirmed": True,
            "dropoff_pin_confirmed": False,
            "estimated_fare": 3.82,
            "payment_method": "wallet",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["pickup_place_id"] == "pickup-001"
    assert payload["pickup_reference"] == "Torre A"
    assert payload["coverage_zone_id"] == "merida_centro"
    assert payload["route_distance_meters"] == 3200
    assert payload["route_provider"] == "google_routes"
    assert payload["pickup_pin_confirmed"] is True
    assert payload["dropoff_pin_confirmed"] is False

    request_call = mobility_service.request_service.await_args
    assert request_call.kwargs["pickup_place_id"] == "pickup-001"
    assert request_call.kwargs["dropoff_place_id"] == "dropoff-001"
    assert request_call.kwargs["pickup_reference"] == "Torre A"
    assert request_call.kwargs["dropoff_reference"] == "Frente a la plaza"
    assert request_call.kwargs["coverage_zone_id"] == "merida_centro"
    assert request_call.kwargs["route_distance_meters"] == 3200
    assert request_call.kwargs["route_duration_seconds"] == 540
    assert request_call.kwargs["route_provider"] == "google_routes"
    assert request_call.kwargs["pickup_pin_confirmed"] is True
    assert request_call.kwargs["dropoff_pin_confirmed"] is False


async def test_accept_service_requires_driver_role(
    services_client: AsyncClient,
    services_user_context: dict[str, str],
    override_mobility_service: Callable[[Any], None],
) -> None:
    services_user_context["role"] = "cliente"
    mobility_service = AsyncMock()
    override_mobility_service(mobility_service)

    response = await services_client.post("/api/services/service-001/accept")

    assert response.status_code == 403
    assert response.json()["detail"] == "Solo conductores pueden aceptar servicios"
    mobility_service.accept_assignment.assert_not_called()


async def test_complete_service_returns_capture_and_payout_payload(
    services_client: AsyncClient,
    services_user_context: dict[str, str],
    override_mobility_service: Callable[[Any], None],
) -> None:
    services_user_context["role"] = "admin"
    services_user_context["user_id"] = "00000000-0000-0000-0000-000000000999"

    mobility_service = AsyncMock()
    mobility_service.complete_service.return_value = {
        "service": {
            "service_id": "service-001",
            "client_id": "00000000-0000-0000-0000-000000000201",
            "driver_id": "00000000-0000-0000-0000-000000000202",
            "status": "finalizado",
            "pickup_lat": 8.59,
            "pickup_lng": -71.14,
            "dropoff_lat": 8.61,
            "dropoff_lng": -71.13,
            "estimated_fare": 8.5,
            "fare": 9.0,
            "created_at": None,
            "started_at": None,
            "completed_at": None,
            "cancellation_reason": None,
        },
        "hold_capture": {"hold": {"hold_id": "hold-001", "status": "charged"}},
        "driver_payout": {"wallet": {"wallet_id": "wallet-driver", "balance": 19.0}},
    }
    override_mobility_service(mobility_service)

    response = await services_client.post(
        "/api/services/service-001/complete",
        json={"fare": 9.0},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["service"]["status"] == "finalizado"
    assert payload["hold_capture"]["hold"]["status"] == "charged"
    assert payload["driver_payout"]["wallet"]["wallet_id"] == "wallet-driver"
    mobility_service.complete_service.assert_awaited_once()
