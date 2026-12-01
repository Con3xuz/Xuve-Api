"""feat: P2P payment fields — pago_movil on stores/users, pagado_comercio order status

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
Create Date: 2026-04-26 01:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c2d3e4f5a6b7"
down_revision = "b1c2d3e4f5a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── 1. Ampliar CHECK en orders para incluir 'pagado_comercio' ──────────
    op.execute("ALTER TABLE orders DROP CONSTRAINT ck_orders_status")
    op.execute(
        "ALTER TABLE orders ADD CONSTRAINT ck_orders_status "
        "CHECK (status IN ('creada','aceptada','pagado_comercio','preparando','recogida','entregada','cancelada'))"
    )

    # ── 2. Datos P2P del Comercio (en la tabla stores) ────────────────────
    op.add_column("stores", sa.Column("pago_movil_phone",   sa.String(32), nullable=True))
    op.add_column("stores", sa.Column("pago_movil_bank",    sa.String(80), nullable=True))
    op.add_column("stores", sa.Column("pago_movil_cedula",  sa.String(20), nullable=True))

    # ── 3. Datos P2P del Repartidor (en la tabla users) ───────────────────
    # phone ya existe; añadimos cedula y banco para pago_movil
    op.add_column("users", sa.Column("cedula",         sa.String(20), nullable=True))
    op.add_column("users", sa.Column("pago_movil_bank", sa.String(80), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "pago_movil_bank")
    op.drop_column("users", "cedula")
    op.drop_column("stores", "pago_movil_cedula")
    op.drop_column("stores", "pago_movil_bank")
    op.drop_column("stores", "pago_movil_phone")

    op.execute("ALTER TABLE orders DROP CONSTRAINT ck_orders_status")
    op.execute(
        "ALTER TABLE orders ADD CONSTRAINT ck_orders_status "
        "CHECK (status IN ('creada','aceptada','preparando','recogida','entregada','cancelada'))"
    )
