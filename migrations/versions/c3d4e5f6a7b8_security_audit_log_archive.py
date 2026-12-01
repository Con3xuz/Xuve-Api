"""security: create audit_logs_archive table for cold storage of old logs

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-04-23 00:00:00.000000

Rationale:
  audit_logs are immutable (trigger prevents DELETE/UPDATE) so old records
  cannot be purged.  This archive table stores copies of records older than
  90 days in a separate table that operators can export to cold storage
  (S3, GCS) and eventually truncate independently of the hot table.
  The id column is the PK and also the unique key from the source table,
  making the copy operation idempotent (ON CONFLICT DO NOTHING).
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3d4e5f6a7b8"
down_revision: Union[str, Sequence[str], None] = "b2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "audit_logs_archive",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("target_entity", sa.String(length=80), nullable=False),
        sa.Column("target_id", sa.UUID(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column(
            "result",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'success'"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "archived_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_logs_archive_actor_id", "audit_logs_archive", ["actor_id"], unique=False
    )
    op.create_index(
        "ix_audit_logs_archive_created_at", "audit_logs_archive", ["created_at"], unique=False
    )
    op.create_index(
        "ix_audit_logs_archive_archived_at", "audit_logs_archive", ["archived_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_audit_logs_archive_archived_at", table_name="audit_logs_archive")
    op.drop_index("ix_audit_logs_archive_created_at", table_name="audit_logs_archive")
    op.drop_index("ix_audit_logs_archive_actor_id", table_name="audit_logs_archive")
    op.drop_table("audit_logs_archive")
