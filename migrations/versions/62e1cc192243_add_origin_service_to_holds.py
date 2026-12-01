"""add_origin_service_to_holds

Revision ID: 62e1cc192243
Revises: e5f6a7b8c9d0
Create Date: 2026-04-23 22:00:50.896396

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '62e1cc192243'
down_revision: Union[str, Sequence[str], None] = 'e5f6a7b8c9d0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('holds', sa.Column('origin_service', sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column('holds', 'origin_service')
