"""security: add token denylist table for JWT jti revocation

Revision ID: c9a4f1d2e6b3
Revises: b7e3f9a2c4d1
Create Date: 2026-04-22 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c9a4f1d2e6b3"
down_revision: Union[str, Sequence[str], None] = "b7e3f9a2c4d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "token_denylist",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column("jti", sa.String(length=64), nullable=False),
        sa.Column("token_type", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_token_denylist")),
        sa.UniqueConstraint("jti", name="uq_token_denylist_jti"),
    )
    op.create_index(
        "ix_token_denylist_expires_at",
        "token_denylist",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_token_denylist_token_type",
        "token_denylist",
        ["token_type"],
        unique=False,
    )
    op.create_index(
        "ix_token_denylist_created_at",
        "token_denylist",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_token_denylist_created_at", table_name="token_denylist")
    op.drop_index("ix_token_denylist_token_type", table_name="token_denylist")
    op.drop_index("ix_token_denylist_expires_at", table_name="token_denylist")
    op.drop_table("token_denylist")
