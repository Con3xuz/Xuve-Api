"""security: widen mfa_secret column for encrypted storage

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-04-23 00:00:00.000000

Rationale:
  MFA secrets are now stored as Fernet-encrypted tokens (AES-128-CBC + HMAC-SHA256)
  instead of raw base32 strings. A Fernet token for a 32-char plaintext is ~180
  URL-safe base64 characters, so String(64) is too narrow.

  The column is widened to String(255). All existing plaintext secrets are nullified
  because they cannot be re-encrypted here without the runtime OMNI_ENCRYPTION_KEY.
  Affected admin/admin_ops users must re-configure MFA via POST /api/auth/mfa/setup
  after this migration is applied.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: Union[str, Sequence[str], None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Clear plaintext secrets — they cannot be re-encrypted without OMNI_ENCRYPTION_KEY
    # at migration time. Admins must re-run POST /api/auth/mfa/setup after deploy.
    op.execute("UPDATE users SET mfa_secret = NULL WHERE mfa_secret IS NOT NULL")
    op.alter_column(
        "users",
        "mfa_secret",
        existing_type=sa.String(length=64),
        type_=sa.String(length=255),
        nullable=True,
    )


def downgrade() -> None:
    # Encrypted values exceed String(64); null them to avoid truncation errors.
    op.execute("UPDATE users SET mfa_secret = NULL WHERE mfa_secret IS NOT NULL")
    op.alter_column(
        "users",
        "mfa_secret",
        existing_type=sa.String(length=255),
        type_=sa.String(length=64),
        nullable=True,
    )
