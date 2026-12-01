"""fix: migrate wallet currency_code from PEN to USD

Revision ID: e1f2a3b4c5d6
Revises: b7e3f9a2c4d1
Create Date: 2026-04-20 00:00:00.000000

PEN was the original server_default set in c1daf3513d72. OMNI operates
in Venezuela with USD / Bs as its dual currency. This migration:
  1. Updates any existing rows with currency_code = 'PEN' to 'USD'.
  2. Alters the column server_default to 'USD'.

Downgrade only restores the default; it does NOT revert data rows because
converting USD back to PEN would corrupt live balances.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "b7e3f9a2c4d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE wallets SET currency_code = 'USD' WHERE currency_code = 'PEN'")
    op.alter_column(
        "wallets",
        "currency_code",
        server_default=sa.text("'USD'"),
        existing_type=sa.String(length=3),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "wallets",
        "currency_code",
        server_default=sa.text("'PEN'"),
        existing_type=sa.String(length=3),
        existing_nullable=False,
    )
