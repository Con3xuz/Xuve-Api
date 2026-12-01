"""p2p: snapshot bank_name and phone in recharge requests

Revision ID: a1b2c3d4e5f6
Revises: fab1c2d3e4f5
Create Date: 2026-04-22 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "fab1c2d3e4f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "wallet_recharge_requests",
        sa.Column("bank_name", sa.String(120), nullable=True),
    )
    op.add_column(
        "wallet_recharge_requests",
        sa.Column("phone", sa.String(32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("wallet_recharge_requests", "phone")
    op.drop_column("wallet_recharge_requests", "bank_name")
