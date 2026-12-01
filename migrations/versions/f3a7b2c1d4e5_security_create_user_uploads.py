"""security: create user_uploads table for quota enforcement and access control

Revision ID: f3a7b2c1d4e5
Revises: d4e5f6a7b8c9
Create Date: 2026-04-21 00:00:00.000000

Tracks every file uploaded by a user. Enables:
  - Per-user quota enforcement (max 10 files / 50 MB) before writing to disk.
  - Authenticated GET: only the uploader (or a service co-participant) may
    download a file — public access to /uploads/{filename} is removed.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f3a7b2c1d4e5"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_uploads",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(200), nullable=False),
        sa.Column("original_ext", sa.String(10), nullable=False),
        sa.Column("file_size", sa.BigInteger, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_user_uploads_user_id", "user_uploads", ["user_id"])
    op.create_index("ix_user_uploads_filename", "user_uploads", ["filename"])


def downgrade() -> None:
    op.drop_index("ix_user_uploads_filename", table_name="user_uploads")
    op.drop_index("ix_user_uploads_user_id", table_name="user_uploads")
    op.drop_table("user_uploads")
