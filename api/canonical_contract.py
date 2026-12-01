from __future__ import annotations

import logging

from utils.observability import log_event

CANONICAL_DEFAULT_ROLE = "cliente"

CANONICAL_ROLES = frozenset(
    {
        "cliente",
        "conductor",
        "repartidor",
        "comercio",
        "admin",
        "admin_ops",
        "admin_kyc",
        "rent_owner",
        "carga_pesada",
        "line_admin",
        "chofer_linea",
        "medico",
    }
)

LEGACY_ROLE_TO_CANONICAL_ROLE: dict[str, str] = {
    "user": "cliente",
    "driver": "conductor",
    "socio_conductor": "conductor",
    "socio_repartidor": "repartidor",
    "socio_comercial": "comercio",
}

CANONICAL_ROLE_TO_LEGACY_ROLE: dict[str, str] = {
    "cliente": "user",
    "conductor": "driver",
    "repartidor": "socio_repartidor",
    "comercio": "socio_comercial",
}

CANONICAL_SERVICE_STATUSES = (
    "solicitado",
    "asignado",
    "en_curso",
    "finalizado",
    "cancelado",
)

LEGACY_SERVICE_STATUS_TO_CANONICAL_STATUS: dict[str, str] = {
    "pending": "solicitado",
    "matching": "solicitado",
    "accepted": "asignado",
    "in_progress": "en_curso",
    "completed": "finalizado",
    "cancelled": "cancelado",
}

CANONICAL_MARKET_ORDER_STATUSES = (
    "creada",
    "aceptada",
    "preparando",
    "recogida",
    "entregada",
    "cancelada",
)

LEGACY_MARKET_ORDER_STATUS_TO_CANONICAL_STATUS: dict[str, str] = {
    "pending": "creada",
    "accepted": "aceptada",
    "preparing": "preparando",
    "ready": "recogida",
    "delivering": "recogida",
    "completed": "entregada",
    "cancelled": "cancelada",
}

CANONICAL_SERVICE_RESPONSE_FIELDS = frozenset(
    {
        "service_id",
        "client_id",
        "driver_id",
        "status",
        "pickup_lat",
        "pickup_lng",
        "dropoff_lat",
        "dropoff_lng",
        "estimated_fare",
        "fare",
        "created_at",
        "started_at",
        "completed_at",
        "cancellation_reason",
    }
)


def normalize_role_to_canonical_role(
    role_name: str,
    *,
    logger: logging.Logger | None = None,
    context: str,
) -> str:
    normalized_role = LEGACY_ROLE_TO_CANONICAL_ROLE.get(role_name, role_name)
    if logger and normalized_role != role_name:
        log_event(
            logger,
            "contract.legacy_role_input_detected",
            context=context,
            role_input=role_name,
            role_canonical=normalized_role,
        )
    return normalized_role


def map_role_to_legacy_contract(
    role_name: str,
    *,
    logger: logging.Logger | None = None,
    context: str,
) -> str:
    mapped_role = CANONICAL_ROLE_TO_LEGACY_ROLE.get(role_name, role_name)
    if logger and mapped_role != role_name:
        log_event(
            logger,
            "contract.legacy_role_output_emitted",
            context=context,
            role_canonical=role_name,
            role_legacy=mapped_role,
        )
    return mapped_role
