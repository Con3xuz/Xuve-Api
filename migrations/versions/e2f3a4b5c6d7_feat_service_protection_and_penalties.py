"""feat: sistema de protección al prestador, pending_release y penalizaciones

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
Create Date: 2026-04-26 00:00:00.000000

Changes:
- services: ampliar CHECK de status para incluir conductor_llego, pending_release,
  en_disputa_cobro
- services: agregar columnas de doble validación y protección al prestador
  (driver_arrived_at, passenger_boarded_at, driver_completed_at,
   pending_release_since, pending_release_alerted)
- Nueva tabla: service_disputes (disputas de cobro y completado falso entre
  conductor y cliente)
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e2f3a4b5c6d7"
down_revision: Union[str, Sequence[str], None] = "d1e2f3a4b5c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── services: ampliar constraint de estado ────────────────────────────────
    op.drop_constraint("ck_services_status", "services", type_="check")
    op.create_check_constraint(
        "ck_services_status",
        "services",
        "status IN ("
        "'solicitado','asignado','conductor_llego','en_curso',"
        "'pending_release','en_disputa_cobro','finalizado','cancelado'"
        ")",
    )

    # ── services: doble validación taxi ──────────────────────────────────────
    op.add_column(
        "services",
        sa.Column("driver_arrived_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("passenger_boarded_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Servicios ya en_curso o posteriores cuentan como con abordaje confirmado
    op.execute(
        "UPDATE services SET passenger_boarded_at = started_at "
        "WHERE status IN ('en_curso','finalizado','cancelado') "
        "AND started_at IS NOT NULL"
    )

    # ── services: protección al prestador (pending_release) ───────────────────
    op.add_column(
        "services",
        sa.Column("driver_completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("pending_release_since", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column(
            "pending_release_alerted",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
    )

    # ── Tabla service_disputes ────────────────────────────────────────────────
    op.create_table(
        "service_disputes",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "service_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("services.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "complainant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "accused_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("dispute_type", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'abierta'"),
        ),
        sa.Column("resolution", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('abierta','en_revision','resuelta','cerrada')",
            name="ck_service_disputes_status",
        ),
        sa.CheckConstraint(
            "dispute_type IN ('no_pago','completado_falso')",
            name="ck_service_disputes_type",
        ),
        sa.UniqueConstraint("service_id", name="uq_service_disputes_service_id"),
    )
    op.create_index("ix_service_disputes_service_id", "service_disputes", ["service_id"])
    op.create_index("ix_service_disputes_complainant_id", "service_disputes", ["complainant_id"])
    op.create_index("ix_service_disputes_status", "service_disputes", ["status"])
    op.create_index("ix_service_disputes_created_at", "service_disputes", ["created_at"])


def downgrade() -> None:
    # Eliminar tabla service_disputes
    op.drop_index("ix_service_disputes_created_at", table_name="service_disputes")
    op.drop_index("ix_service_disputes_status", table_name="service_disputes")
    op.drop_index("ix_service_disputes_complainant_id", table_name="service_disputes")
    op.drop_index("ix_service_disputes_service_id", table_name="service_disputes")
    op.drop_table("service_disputes")

    # Revertir columnas de services
    op.drop_column("services", "pending_release_alerted")
    op.drop_column("services", "pending_release_since")
    op.drop_column("services", "driver_completed_at")
    op.drop_column("services", "passenger_boarded_at")
    op.drop_column("services", "driver_arrived_at")

    # Revertir constraint de estado
    op.drop_constraint("ck_services_status", "services", type_="check")
    op.create_check_constraint(
        "ck_services_status",
        "services",
        "status IN ('solicitado','asignado','en_curso','finalizado','cancelado')",
    )
