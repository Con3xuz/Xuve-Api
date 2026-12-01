"""feat: persist geo metadata for mobility requests

Revision ID: d4e5f6a7b8c9
Revises: c2d3e4f5a6b7
Create Date: 2026-05-12 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d4e5f6a7b8c9"
down_revision = "c2d3e4f5a6b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("services", sa.Column("pickup_place_id", sa.String(length=128), nullable=True))
    op.add_column("services", sa.Column("dropoff_place_id", sa.String(length=128), nullable=True))
    op.add_column("services", sa.Column("pickup_reference", sa.Text(), nullable=True))
    op.add_column("services", sa.Column("dropoff_reference", sa.Text(), nullable=True))
    op.add_column("services", sa.Column("coverage_zone_id", sa.String(length=64), nullable=True))
    op.add_column("services", sa.Column("route_distance_meters", sa.Integer(), nullable=True))
    op.add_column("services", sa.Column("route_duration_seconds", sa.Integer(), nullable=True))
    op.add_column("services", sa.Column("route_provider", sa.String(length=64), nullable=True))
    op.add_column(
        "services",
        sa.Column(
            "pickup_pin_confirmed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "services",
        sa.Column(
            "dropoff_pin_confirmed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    op.create_index("ix_services_coverage_zone_id", "services", ["coverage_zone_id"], unique=False)
    op.create_check_constraint(
        "ck_services_route_distance_non_negative",
        "services",
        "route_distance_meters IS NULL OR route_distance_meters >= 0",
    )
    op.create_check_constraint(
        "ck_services_route_duration_non_negative",
        "services",
        "route_duration_seconds IS NULL OR route_duration_seconds >= 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_services_route_duration_non_negative", "services", type_="check")
    op.drop_constraint("ck_services_route_distance_non_negative", "services", type_="check")
    op.drop_index("ix_services_coverage_zone_id", table_name="services")
    op.drop_column("services", "dropoff_pin_confirmed")
    op.drop_column("services", "pickup_pin_confirmed")
    op.drop_column("services", "route_provider")
    op.drop_column("services", "route_duration_seconds")
    op.drop_column("services", "route_distance_meters")
    op.drop_column("services", "coverage_zone_id")
    op.drop_column("services", "dropoff_reference")
    op.drop_column("services", "pickup_reference")
    op.drop_column("services", "dropoff_place_id")
    op.drop_column("services", "pickup_place_id")
