from __future__ import annotations

import logging

from api import canonical_contract


def _capture_events(monkeypatch):  # noqa: ANN001
    events: list[tuple[str, dict]] = []

    def _fake_log_event(logger, event: str, **fields):  # noqa: ANN001
        _ = logger
        events.append((event, fields))

    monkeypatch.setattr(canonical_contract, "log_event", _fake_log_event)
    return events


def test_normalize_role_to_canonical_role_maps_legacy_input_and_logs(
    monkeypatch,
) -> None:
    events = _capture_events(monkeypatch)

    result = canonical_contract.normalize_role_to_canonical_role(
        "driver",
        logger=logging.getLogger("test.contract"),
        context="auth.role_input",
    )

    assert result == "conductor"
    assert len(events) == 1
    event_name, fields = events[0]
    assert event_name == "contract.legacy_role_input_detected"
    assert fields["context"] == "auth.role_input"
    assert fields["role_input"] == "driver"
    assert fields["role_canonical"] == "conductor"


def test_normalize_role_to_canonical_role_keeps_canonical_role_without_log(
    monkeypatch,
) -> None:
    events = _capture_events(monkeypatch)

    result = canonical_contract.normalize_role_to_canonical_role(
        "cliente",
        logger=logging.getLogger("test.contract"),
        context="auth.role_input",
    )

    assert result == "cliente"
    assert events == []


def test_map_role_to_legacy_contract_maps_canonical_output_and_logs(
    monkeypatch,
) -> None:
    events = _capture_events(monkeypatch)

    result = canonical_contract.map_role_to_legacy_contract(
        "conductor",
        logger=logging.getLogger("test.contract"),
        context="auth.role_output",
    )

    assert result == "driver"
    assert len(events) == 1
    event_name, fields = events[0]
    assert event_name == "contract.legacy_role_output_emitted"
    assert fields["context"] == "auth.role_output"
    assert fields["role_canonical"] == "conductor"
    assert fields["role_legacy"] == "driver"


def test_map_role_to_legacy_contract_keeps_unknown_role_without_log(
    monkeypatch,
) -> None:
    events = _capture_events(monkeypatch)

    result = canonical_contract.map_role_to_legacy_contract(
        "medico",
        logger=logging.getLogger("test.contract"),
        context="auth.role_output",
    )

    assert result == "medico"
    assert events == []


def test_canonical_service_response_fields_exclude_legacy_aliases() -> None:
    assert "client_id" in canonical_contract.CANONICAL_SERVICE_RESPONSE_FIELDS
    assert "user_id" not in canonical_contract.CANONICAL_SERVICE_RESPONSE_FIELDS
    assert "total_amount" not in canonical_contract.CANONICAL_SERVICE_RESPONSE_FIELDS
    assert "price" not in canonical_contract.CANONICAL_SERVICE_RESPONSE_FIELDS
    assert "available" not in canonical_contract.CANONICAL_SERVICE_RESPONSE_FIELDS


def test_status_sets_are_canonical_only() -> None:
    assert set(canonical_contract.CANONICAL_SERVICE_STATUSES) == {
        "solicitado",
        "asignado",
        "en_curso",
        "finalizado",
        "cancelado",
    }
    assert set(canonical_contract.CANONICAL_MARKET_ORDER_STATUSES) == {
        "creada",
        "aceptada",
        "preparando",
        "recogida",
        "entregada",
        "cancelada",
    }


def test_legacy_status_mapping_values_are_canonical() -> None:
    assert set(canonical_contract.LEGACY_SERVICE_STATUS_TO_CANONICAL_STATUS.values()).issubset(
        set(canonical_contract.CANONICAL_SERVICE_STATUSES)
    )
    assert set(
        canonical_contract.LEGACY_MARKET_ORDER_STATUS_TO_CANONICAL_STATUS.values()
    ).issubset(set(canonical_contract.CANONICAL_MARKET_ORDER_STATUSES))


def test_default_role_is_valid_canonical_role() -> None:
    assert canonical_contract.CANONICAL_DEFAULT_ROLE in canonical_contract.CANONICAL_ROLES
