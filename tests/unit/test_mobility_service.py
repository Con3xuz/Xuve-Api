from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from application.services.mobility_service import (
    AuthorizationError,
    InvalidServiceRequestError,
    InvalidStateTransitionError,
    MobilityService,
)

pytestmark = pytest.mark.asyncio


def _build_service(
    *,
    service_id: uuid.UUID,
    client_id: uuid.UUID,
    driver_id: uuid.UUID | None,
    status: str,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=service_id,
        client_id=client_id,
        assigned_driver_id=driver_id,
        status=status,
        origin_lat=8.5921,
        origin_lon=-71.1439,
        dest_lat=8.6021,
        dest_lon=-71.1339,
        fare_estimate=Decimal("15.00"),
        fare_final=None,
        pickup_address=None,
        dropoff_address=None,
        pickup_place_id=None,
        dropoff_place_id=None,
        pickup_reference=None,
        dropoff_reference=None,
        coverage_zone_id=None,
        route_distance_meters=None,
        route_duration_seconds=None,
        route_provider=None,
        pickup_pin_confirmed=None,
        dropoff_pin_confirmed=None,
        created_at=now,
        started_at=None,
        finished_at=None,
        cancellation_reason=None,
        client_arrival_confirmed=None,
        driver_arrived_at=None,
        passenger_boarded_at=None,
        driver_completed_at=None,
        pending_release_since=None,
    )


def _build_assignment(
    *,
    service_id: uuid.UUID,
    driver_id: uuid.UUID,
    status: str = "pendiente",
    expires_in_seconds: int | None = 30,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    expires_at = (
        now + timedelta(seconds=expires_in_seconds)
        if expires_in_seconds is not None
        else None
    )
    return SimpleNamespace(
        id=uuid.uuid4(),
        service_id=service_id,
        driver_id=driver_id,
        status=status,
        offered_at=now,
        responded_at=None,
        expires_at=expires_at,
    )


def _build_availability(
    *,
    driver_id: uuid.UUID,
    lat: float | None,
    lon: float | None,
) -> SimpleNamespace:
    return SimpleNamespace(
        driver_id=driver_id,
        current_lat=lat,
        current_lon=lon,
        last_seen_at=datetime.now(timezone.utc),
    )


async def test_complete_service_requires_admin_access(
    async_session_mock: AsyncMock,
) -> None:
    service_id = uuid.uuid4()
    client_id = uuid.uuid4()
    driver_id = uuid.uuid4()

    mobility_repository = AsyncMock()
    mobility_repository.get_service_by_id.return_value = _build_service(
        service_id=service_id,
        client_id=client_id,
        driver_id=driver_id,
        status="solicitado",
    )
    wallet_service = AsyncMock()

    mobility_service = MobilityService(
        session=async_session_mock,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
    )

    with pytest.raises(AuthorizationError):
        await mobility_service.complete_service(
            service_id=str(service_id),
            actor_user_id=str(driver_id),
            is_admin=False,
        )

    wallet_service.capture_hold_by_reference.assert_not_called()
    mobility_repository.update_service_status.assert_not_called()
    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_not_called()


async def test_start_service_rejects_when_service_is_not_asignado(
    async_session_mock: AsyncMock,
) -> None:
    service_id = uuid.uuid4()
    client_id = uuid.uuid4()
    driver_id = uuid.uuid4()

    mobility_repository = AsyncMock()
    mobility_repository.get_service_by_id.return_value = _build_service(
        service_id=service_id,
        client_id=client_id,
        driver_id=driver_id,
        status="solicitado",
    )
    wallet_service = AsyncMock()

    mobility_service = MobilityService(
        session=async_session_mock,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
    )

    with pytest.raises(InvalidStateTransitionError):
        await mobility_service.start_service(
            service_id=str(service_id),
            driver_user_id=str(driver_id),
        )

    mobility_repository.update_service_status.assert_not_called()
    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_awaited_once()


async def test_request_service_dispatches_nearest_available_driver(
    async_session_mock: AsyncMock,
) -> None:
    service_id = uuid.uuid4()
    client_id = uuid.uuid4()
    near_driver_id = uuid.uuid4()
    far_driver_id = uuid.uuid4()

    service = _build_service(
        service_id=service_id,
        client_id=client_id,
        driver_id=None,
        status="solicitado",
    )
    selected_assignment = _build_assignment(
        service_id=service_id,
        driver_id=near_driver_id,
        status="pendiente",
    )
    mobility_repository = AsyncMock()
    mobility_repository.create_service.return_value = service
    mobility_repository.has_unrated_finalizado_service.return_value = False
    mobility_repository.list_assignments_for_service.return_value = []
    mobility_repository.find_available_drivers.return_value = [
        _build_availability(driver_id=far_driver_id, lat=8.7921, lon=-71.3439),
        _build_availability(driver_id=near_driver_id, lat=8.5922, lon=-71.1440),
    ]
    mobility_repository.create_service_assignment.return_value = selected_assignment

    wallet_service = AsyncMock()
    wallet_service.process_payment_hold.return_value = {"hold": {"hold_id": "h1"}}

    mobility_service = MobilityService(
        session=async_session_mock,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
    )

    result = await mobility_service.request_service(
        client_user_id=str(client_id),
        pickup_lat=service.origin_lat,
        pickup_lng=service.origin_lon,
        dropoff_lat=service.dest_lat,
        dropoff_lng=service.dest_lon,
        pickup_reference="Frente al centro comercial",
        pickup_pin_confirmed=True,
        estimated_fare=15.0,
    )

    create_assignment_call = mobility_repository.create_service_assignment.await_args
    assert create_assignment_call.kwargs["driver_id"] == near_driver_id
    assert result["assignments"][0]["driver_id"] == str(near_driver_id)
    async_session_mock.commit.assert_awaited_once()


async def test_request_service_persists_geo_metadata_from_server_quote(
    async_session_mock: AsyncMock,
) -> None:
    service_id = uuid.uuid4()
    client_id = uuid.uuid4()
    service = _build_service(
        service_id=service_id,
        client_id=client_id,
        driver_id=None,
        status="solicitado",
    )

    mobility_repository = AsyncMock()
    mobility_repository.has_unrated_finalizado_service.return_value = False
    mobility_repository.create_service.return_value = service
    mobility_repository.list_assignments_for_service.return_value = []
    mobility_repository.find_available_drivers.return_value = []

    wallet_service = AsyncMock()
    wallet_service.process_payment_hold.return_value = {"hold": {"hold_id": "h1"}}

    geo_service = SimpleNamespace()
    geo_service.validate_coverage = lambda **_: {
        "is_covered": True,
        "zone_id": "merida_centro",
        "zone_name": "Centro de Mérida",
    }
    geo_service.get_route_metrics = AsyncMock(return_value={
        "distance_meters": 3200,
        "duration_seconds": 540,
        "provider": "google_routes",
        "polyline": "encoded-route",
        "route_coordinates": [],
    })
    geo_service.rank_driver_candidates = AsyncMock(return_value=[])

    mobility_service = MobilityService(
        session=async_session_mock,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
        geo_service=geo_service,
    )

    await mobility_service.request_service(
        client_user_id=str(client_id),
        pickup_lat=service.origin_lat,
        pickup_lng=service.origin_lon,
        dropoff_lat=service.dest_lat,
        dropoff_lng=service.dest_lon,
        estimated_fare=7.5,
        pickup_address="Centro",
        dropoff_address="Terminal",
        pickup_place_id="pickup-001",
        dropoff_place_id="dropoff-001",
        pickup_reference="Torre A",
        dropoff_reference="Frente a la plaza",
        coverage_zone_id="client-zone",
        route_distance_meters=9999,
        route_duration_seconds=999,
        route_provider="client-provider",
        pickup_pin_confirmed=True,
        dropoff_pin_confirmed=False,
    )

    create_service_call = mobility_repository.create_service.await_args
    assert create_service_call.kwargs["pickup_place_id"] == "pickup-001"
    assert create_service_call.kwargs["dropoff_place_id"] == "dropoff-001"
    assert create_service_call.kwargs["pickup_reference"] == "Torre A"
    assert create_service_call.kwargs["dropoff_reference"] == "Frente a la plaza"
    assert create_service_call.kwargs["coverage_zone_id"] == "merida_centro"
    assert create_service_call.kwargs["route_distance_meters"] == 3200
    assert create_service_call.kwargs["route_duration_seconds"] == 540
    assert create_service_call.kwargs["route_provider"] == "google_routes"
    assert create_service_call.kwargs["pickup_pin_confirmed"] is True
    assert create_service_call.kwargs["dropoff_pin_confirmed"] is False

    hold_call = wallet_service.process_payment_hold.await_args
    assert hold_call.kwargs["amount_usd"] == Decimal("3.82")


async def test_request_service_requires_pickup_reference_and_confirmed_pin(
    async_session_mock: AsyncMock,
) -> None:
    client_id = uuid.uuid4()
    mobility_repository = AsyncMock()
    wallet_service = AsyncMock()

    mobility_service = MobilityService(
        session=async_session_mock,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
    )

    with pytest.raises(InvalidServiceRequestError):
        await mobility_service.request_service(
            client_user_id=str(client_id),
            pickup_lat=8.5921,
            pickup_lng=-71.1439,
            dropoff_lat=8.6021,
            dropoff_lng=-71.1339,
            pickup_reference="",
            pickup_pin_confirmed=True,
            estimated_fare=7.5,
        )

    with pytest.raises(InvalidServiceRequestError):
        await mobility_service.request_service(
            client_user_id=str(client_id),
            pickup_lat=8.5921,
            pickup_lng=-71.1439,
            dropoff_lat=8.6021,
            dropoff_lng=-71.1339,
            pickup_reference="Torre A",
            pickup_pin_confirmed=False,
            estimated_fare=7.5,
        )

    mobility_repository.create_service.assert_not_called()
    wallet_service.process_payment_hold.assert_not_called()
    async_session_mock.commit.assert_not_called()


async def test_expire_stale_services_retries_next_driver_after_assignment_expiry(
    async_session_mock: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service_id = uuid.uuid4()
    client_id = uuid.uuid4()
    first_driver_id = uuid.uuid4()
    second_driver_id = uuid.uuid4()

    expired_assignment = _build_assignment(
        service_id=service_id,
        driver_id=first_driver_id,
        status="rechazado",
        expires_in_seconds=-10,
    )
    retry_assignment = _build_assignment(
        service_id=service_id,
        driver_id=second_driver_id,
        status="pendiente",
    )
    service = _build_service(
        service_id=service_id,
        client_id=client_id,
        driver_id=None,
        status="solicitado",
    )

    mobility_repository = AsyncMock()
    mobility_repository.expire_pending_assignments.return_value = [expired_assignment]
    mobility_repository.get_service_by_id.return_value = service
    mobility_repository.list_assignments_for_service.return_value = [expired_assignment]
    mobility_repository.find_available_drivers.return_value = [
        _build_availability(driver_id=first_driver_id, lat=8.5922, lon=-71.1440),
        _build_availability(driver_id=second_driver_id, lat=8.5923, lon=-71.1441),
    ]
    mobility_repository.create_service_assignment.return_value = retry_assignment
    mobility_repository.expire_stale_services.return_value = []

    wallet_service = AsyncMock()
    @asynccontextmanager
    async def _lock(*_args, **_kwargs):
        yield True
    monkeypatch.setattr("application.services.mobility_service._acquire_lock", _lock)

    mobility_service = MobilityService(
        session=async_session_mock,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
    )

    lifecycle = await mobility_service.expire_stale_services(timeout_seconds=180)

    create_assignment_call = mobility_repository.create_service_assignment.await_args
    assert create_assignment_call.kwargs["driver_id"] == second_driver_id
    assert any(event["event"] == "retry_dispatched" for event in lifecycle)
    async_session_mock.commit.assert_awaited_once()


async def test_expire_stale_services_releases_hold_for_cancelled_services(
    async_session_mock: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service_id = uuid.uuid4()
    client_id = uuid.uuid4()
    stale_service = _build_service(
        service_id=service_id,
        client_id=client_id,
        driver_id=None,
        status="cancelado",
    )

    mobility_repository = AsyncMock()
    mobility_repository.expire_pending_assignments.return_value = []
    mobility_repository.expire_stale_services.return_value = [stale_service]

    wallet_service = AsyncMock()
    wallet_service.get_active_hold_by_reference.return_value = {"hold_id": "hold-123"}
    wallet_service.release_hold.return_value = {
        "hold_id": "hold-123",
        "status": "released",
    }
    @asynccontextmanager
    async def _lock(*_args, **_kwargs):
        yield True
    monkeypatch.setattr("application.services.mobility_service._acquire_lock", _lock)

    mobility_service = MobilityService(
        session=async_session_mock,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
    )

    lifecycle = await mobility_service.expire_stale_services(timeout_seconds=180)

    wallet_service.release_hold.assert_awaited_once_with(
        user_id=str(client_id),
        hold_id="hold-123",
        auto_commit=False,
    )
    assert lifecycle[0]["hold_resolution"]["status"] == "released"
    async_session_mock.commit.assert_awaited_once()
