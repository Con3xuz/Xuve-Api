"""feat: trust system — ratings, disputes, strikes, taxi arrival confirmation

Revision ID: d1e2f3a4b5c6
Revises: fab1c2d3e4f5
Create Date: 2026-04-26 00:00:00.000000

Changes:
- users: add strikes (int), rating_avg (numeric 4,2), total_ratings (int)
- stores: add rating_avg (numeric 4,2), total_ratings (int)
- orders: extend status CHECK to include 'completada' and 'en_disputa'
- services: add client_arrival_confirmed (bool, default false)
- New table: order_ratings (valoración mútua entre partes de un pedido)
- New table: disputes (disputa levantada por el cliente)
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d1e2f3a4b5c6"
down_revision: Union[str, Sequence[str], None] = "fab1c2d3e4f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── users: campos de confianza ────────────────────────────────────────────
    op.add_column(
        "users",
        sa.Column("strikes", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "users",
        sa.Column("rating_avg", sa.Numeric(4, 2), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("total_ratings", sa.Integer(), server_default="0", nullable=False),
    )

    # ── stores: campos de valoración ─────────────────────────────────────────
    op.add_column(
        "stores",
        sa.Column("rating_avg", sa.Numeric(4, 2), nullable=True),
    )
    op.add_column(
        "stores",
        sa.Column("total_ratings", sa.Integer(), server_default="0", nullable=False),
    )

    # ── orders: ampliar constraint de estado ─────────────────────────────────
    op.drop_constraint("ck_orders_status", "orders", type_="check")
    op.create_check_constraint(
        "ck_orders_status",
        "orders",
        "status IN ('creada','aceptada','pagado_comercio','preparando','recogida',"
        "'entregada','completada','en_disputa','cancelada')",
    )

    # ── services: confirmación de llegada por el cliente ──────────────────────
    op.add_column(
        "services",
        sa.Column(
            "client_arrival_confirmed",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
    )
    # Servicios ya activos o finalizados se marcan como confirmados para no bloquearlos.
    op.execute(
        "UPDATE services SET client_arrival_confirmed = true "
        "WHERE status IN ('en_curso', 'finalizado')"
    )

    # ── Tabla order_ratings ───────────────────────────────────────────────────
    op.create_table(
        "order_ratings",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "rater_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "rated_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("score >= 1 AND score <= 5", name="ck_order_ratings_score_range"),
        sa.UniqueConstraint("order_id", "rater_id", name="uq_order_ratings_order_rater"),
    )
    op.create_index("ix_order_ratings_order_id", "order_ratings", ["order_id"])
    op.create_index("ix_order_ratings_rated_id", "order_ratings", ["rated_id"])
    op.create_index("ix_order_ratings_created_at", "order_ratings", ["created_at"])

    # ── Tabla disputes ────────────────────────────────────────────────────────
    op.create_table(
        "disputes",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "complainant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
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
            name="ck_disputes_status",
        ),
        sa.UniqueConstraint("order_id", name="uq_disputes_order_id"),
    )
    op.create_index("ix_disputes_order_id", "disputes", ["order_id"])
    op.create_index("ix_disputes_complainant_id", "disputes", ["complainant_id"])
    op.create_index("ix_disputes_status", "disputes", ["status"])
    op.create_index("ix_disputes_created_at", "disputes", ["created_at"])


def downgrade() -> None:
    # Revertir en orden inverso

    # Eliminar tablas nuevas
    op.drop_index("ix_disputes_created_at", table_name="disputes")
    op.drop_index("ix_disputes_status", table_name="disputes")
    op.drop_index("ix_disputes_complainant_id", table_name="disputes")
    op.drop_index("ix_disputes_order_id", table_name="disputes")
    op.drop_table("disputes")

    op.drop_index("ix_order_ratings_created_at", table_name="order_ratings")
    op.drop_index("ix_order_ratings_rated_id", table_name="order_ratings")
    op.drop_index("ix_order_ratings_order_id", table_name="order_ratings")
    op.drop_table("order_ratings")

    # Revertir services
    op.drop_column("services", "client_arrival_confirmed")

    # Revertir orders constraint
    op.drop_constraint("ck_orders_status", "orders", type_="check")
    op.create_check_constraint(
        "ck_orders_status",
        "orders",
        "status IN ('creada','aceptada','pagado_comercio','preparando','recogida',"
        "'entregada','cancelada')",
    )

    # Revertir stores
    op.drop_column("stores", "total_ratings")
    op.drop_column("stores", "rating_avg")

    # Revertir users
    op.drop_column("users", "total_ratings")
    op.drop_column("users", "rating_avg")
    op.drop_column("users", "strikes")
