"""merge_multiple_heads_sync

Revision ID: 12a645e9551a
Revises: c2d3e4f5a6b7, d6bfe5df2c84, e2f3a4b5c6d7
Create Date: 2026-04-27 06:18:00.948065

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '12a645e9551a'
down_revision: Union[str, Sequence[str], None] = ('e2f3a4b5c6d7', 'a4d9c7e2b1f0', 'd4e5f6a7b8ca')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
