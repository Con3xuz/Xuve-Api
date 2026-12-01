"""perf: índices CONCURRENTLY para hot paths (S-A4)

Revision ID: c4d5e6f7a8b9
Revises: b2c3d4e5f6a7
Create Date: 2026-04-28 09:00:00.000000

Rationale:
  Bajo carga (10k+ usuarios concurrentes) los siguientes lookups disparan
  full table scans:

    - ``users.phone``                    → login y matching de webhooks Pago Móvil.
    - ``users.cedula_last4``             → búsqueda forense / soporte.
    - ``services(status, created_at)``   → dashboard de viajes pendientes.
    - ``service_disputes(complainant_id, status)`` → panel de disputas P2P.
    - ``orders(client_id, status)``      → lista de pedidos del cliente.
    - ``orders(store_id, status)``       → tablero de la tienda.
    - ``delivery_assignments(driver_id, status)``  → cola del repartidor.

  Todos los CREATE INDEX usan CONCURRENTLY para no bloquear escrituras en
  producción. Cada statement va envuelto en ``autocommit_block()`` porque
  CONCURRENTLY rechaza correr dentro de una transacción.

  Si el índice ya existe (por una ejecución previa abortada) se omite
  gracias a IF NOT EXISTS — la migración es idempotente.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "x4d5e6f7a8b9"
down_revision: Union[str, Sequence[str], None] = "x2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_INDICES: tuple[tuple[str, str, str], ...] = (
    ("ix_users_phone_perf",                   "users",                 "phone"),
    ("ix_users_cedula_last4_perf",            "users",                 "cedula_last4"),
    ("ix_services_status_created_at_perf",    "services",              "status, created_at DESC"),
    ("ix_disputes_complainant_status_perf",   "service_disputes",      "complainant_id, status"),
    ("ix_orders_client_status_perf",          "orders",                "client_id, status"),
    ("ix_orders_store_status_perf",           "orders",                "store_id, status"),
    ("ix_delivery_driver_status_perf",        "delivery_assignments",  "driver_id, status"),
)


def upgrade() -> None:
    # CREATE INDEX CONCURRENTLY no puede correr dentro de una transacción.
    # Alembic provee ``autocommit_block`` que cierra la transacción del
    # contexto y la reabre al final.
    with op.get_context().autocommit_block():
        for index_name, table, columns in _INDICES:
            op.execute(
                f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{index_name}" '
                f'ON "{table}" ({columns});'
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for index_name, _, _ in _INDICES:
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{index_name}";')
