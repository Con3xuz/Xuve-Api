"""merge security_encrypt_mfa_secret and add_origin_service_to_holds

Revision ID: a9b8c7d6e5f4
Revises: 62e1cc192243, f6a7b8c9d0e1
Create Date: 2026-04-24 00:00:00.000000

Merges two independent heads that diverged from e5f6a7b8c9d0:
  - 62e1cc192243: adds origin_service_id column to wallet_holds
  - f6a7b8c9d0e1: widens mfa_secret column to 255 chars for Fernet tokens

Both migrations touch different tables so the merge is safe with no conflicts.
"""
from typing import Sequence, Union

revision: str = "a9b8c7d6e5f4"
down_revision: Union[str, Sequence[str]] = ("62e1cc192243", "f6a7b8c9d0e1")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
