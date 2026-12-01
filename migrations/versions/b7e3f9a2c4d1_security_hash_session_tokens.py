"""security: hash plaintext session tokens in sessions table

Revision ID: b7e3f9a2c4d1
Revises: a3f8c2d1e5b7
Create Date: 2026-04-20 00:00:00.000000

Migration rationale:
  The sessions.session_token column previously stored tokens in plaintext.
  A DB breach would have allowed direct token reuse.  This migration hashes
  all existing rows with SHA-256 so stored values can no longer be used as
  credentials directly.  All future sessions created by the application will
  also store only the hash.

  Side-effect: every live session is converted; existing client tokens
  continue to work because the application now hashes before looking up.
"""
from __future__ import annotations

import hashlib
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7e3f9a2c4d1"
down_revision: Union[str, Sequence[str], None] = "a3f8c2d1e5b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()

    rows = bind.execute(
        sa.text("SELECT id, session_token FROM sessions")
    ).fetchall()

    for row in rows:
        row_id, token = row
        token_hash = _sha256(token)
        bind.execute(
            sa.text("UPDATE sessions SET session_token = :h WHERE id = :id"),
            {"h": token_hash, "id": str(row_id)},
        )


def downgrade() -> None:
    # Hashing is one-way; we cannot recover plaintext tokens.
    # Downgrade revokes all active sessions so the old plaintext-lookup
    # code cannot authenticate stale hash values as if they were tokens.
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "UPDATE sessions SET revoked_at = NOW() WHERE revoked_at IS NULL"
        )
    )
