"""create_system_configurations

Revision ID: dd9bfeb4d168
Revises: 9f2a1a6f7b0c
Create Date: 2026-04-14 06:13:07.348572

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'dd9bfeb4d168'
down_revision: Union[str, Sequence[str], None] = '9f2a1a6f7b0c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'system_configurations',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('key', sa.String(length=100), nullable=False),
        sa.Column('value', sa.Text(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('key', name='uq_system_configurations_key')
    )
    op.create_index('ix_system_configurations_key', 'system_configurations', ['key'], unique=False)
    op.create_index('ix_system_configurations_updated_at', 'system_configurations', ['updated_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_system_configurations_updated_at', table_name='system_configurations')
    op.drop_index('ix_system_configurations_key', table_name='system_configurations')
    op.drop_table('system_configurations')
