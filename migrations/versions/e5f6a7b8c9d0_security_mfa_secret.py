"""security: add mfa_secret column to users for TOTP-based MFA

Revision ID: e5f6a7b8c9d0
Revises: c3d4e5f6a7b8
Create Date: 2026-04-23 00:00:00.000000

Rationale:
  Stores a per-user base32-encoded TOTP secret (RFC 6238) that is used to
  validate a second authentication factor for admin and admin_ops roles when
  performing critical actions.  The column is nullable — a NULL value means
  MFA has not been configured for that user yet.  The secret is generated
  server-side (20 random bytes → base32) and never exposed after initial setup.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("mfa_secret", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "mfa_secret")
