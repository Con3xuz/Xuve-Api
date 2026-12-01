"""merge multiple heads

Revision ID: fab1c2d3e4f5
Revises: c9a4f1d2e6b3, a4d9c7e2b1f0
Create Date: 2026-04-22 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "fab1c2d3e4f5"
down_revision: Union[str, Sequence[str], None] = "c9a4f1d2e6b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
