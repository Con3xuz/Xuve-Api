"""chat: add last_read_at to conversation_participants for unread tracking

Revision ID: d4e5f6a7b8ca
Revises: e1f2a3b4c5d6
Create Date: 2026-04-20 00:00:00.000000

Adds last_read_at (nullable timestamp with timezone) to conversation_participants.
This column marks when each participant last read a conversation, enabling the
backend to compute an accurate unread_count per user without extra read-tracking
tables.  Indexed on (conversation_id, user_id) to keep unread-count queries fast.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8ca"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "conversation_participants",
        sa.Column("last_read_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_conv_participants_last_read",
        "conversation_participants",
        ["conversation_id", "user_id", "last_read_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_conv_participants_last_read", table_name="conversation_participants")
    op.drop_column("conversation_participants", "last_read_at")
