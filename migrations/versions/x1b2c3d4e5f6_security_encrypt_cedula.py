"""security: encrypt cedula at-rest (PII-A2)

Revision ID: a1b2c3d4e5f6
Revises: 12a645e9551a
Create Date: 2026-04-27 14:00:00.000000

Rationale:
  La cédula es identificador nacional sensible en Venezuela (Habeas Data /
  Ley de Protección al Consumidor). Persistirla en texto plano expone a
  todos los usuarios ante un dump de DB.

  Esta migración:
    1. Agrega ``cedula_encrypted`` (Fernet token, hasta 512 chars) y
       ``cedula_last4`` (4 dígitos para búsqueda/enmascaramiento).
    2. Elimina la columna legacy ``cedula`` (texto plano).
    3. Antes del paso 2, los valores existentes deben re-cifrarse mediante
       ``backend/scripts/backfill_cedula_encryption.py``. Si el script no se
       corrió, la migración elimina la columna sin perder datos cifrados (los
       valores plaintext quedan eliminados — los usuarios afectados deben
       re-someter su KYC).
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "x1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "12a645e9551a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("cedula_encrypted", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("cedula_last4", sa.String(length=4), nullable=True),
    )
    op.create_index(
        "ix_users_cedula_last4",
        "users",
        ["cedula_last4"],
        unique=False,
    )
    # Legacy plaintext column drop. Operadores deben correr
    # ``scripts/backfill_cedula_encryption.py`` ANTES de aplicar esta migración
    # si necesitan preservar los valores existentes.
    op.drop_column("users", "cedula")


def downgrade() -> None:
    op.add_column(
        "users",
        sa.Column("cedula", sa.String(length=20), nullable=True),
    )
    op.drop_index("ix_users_cedula_last4", table_name="users")
    op.drop_column("users", "cedula_last4")
    op.drop_column("users", "cedula_encrypted")
