"""feat: add pickup_address and dropoff_address columns to services

Revision ID: a3f8c2d1e5b7
Revises: f2d6a7b1e9cf
Create Date: 2026-04-20 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a3f8c2d1e5b7"
down_revision: Union[str, Sequence[str], None] = "f2d6a7b1e9cf"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("services", sa.Column("pickup_address", sa.Text(), nullable=True))
    op.add_column("services", sa.Column("dropoff_address", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("services", "dropoff_address")
    op.drop_column("services", "pickup_address")
