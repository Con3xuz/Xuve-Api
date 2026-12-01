"""PII-A7 regression: ``MobilityService`` serializers truncate coordinates
unless the caller explicitly asks for full precision (active service or
self-view).
"""
from __future__ import annotations

from types import SimpleNamespace

from application.services.mobility_service import MobilityService


def _make_service():
    return SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001",
        client_id="00000000-0000-0000-0000-000000000aa1",
        assigned_driver_id=None,
        status="solicitado",
        origin_lat=10.4895123,
        origin_lon=-66.8794221,
        dest_lat=10.5012345,
        dest_lon=-66.9012345,
        pickup_address=None,
        dropoff_address=None,
        fare_estimate=None,
        fare_final=None,
        created_at=None,
        started_at=None,
        finished_at=None,
        cancellation_reason=None,
        client_arrival_confirmed=False,
        driver_arrived_at=None,
        passenger_boarded_at=None,
        driver_completed_at=None,
        pending_release_since=None,
    )


def _make_availability():
    return SimpleNamespace(
        driver_id="00000000-0000-0000-0000-000000000bb1",
        status="online",
        current_lat=10.4895123,
        current_lon=-66.8794221,
        last_seen_at=None,
    )


def test_service_full_precision_default_keeps_decimals():
    out = MobilityService._serialize_service(_make_service())
    # Default behaviour for in-trip serialization keeps full coords.
    assert out["pickup_lat"] == 10.4895123


def test_service_low_precision_truncates_to_two_decimals():
    out = MobilityService._serialize_service(_make_service(), full_precision=False)
    assert out["pickup_lat"] == 10.48
    assert out["pickup_lng"] == -66.87
    assert out["dropoff_lat"] == 10.50
    assert out["dropoff_lng"] == -66.90


def test_availability_default_truncates_for_external_consumers():
    out = MobilityService._serialize_availability(_make_availability())
    # External consumers (clients, listings) must NOT see exact driver position.
    assert out["current_lat"] == 10.48
    assert out["current_lon"] == -66.87


def test_availability_full_precision_for_owner():
    out = MobilityService._serialize_availability(
        _make_availability(), full_precision=True
    )
    assert out["current_lat"] == 10.4895123
