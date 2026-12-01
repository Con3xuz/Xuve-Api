"""mobility: agrega columna ``version`` a services para optimistic locking (M-A6)

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-04-27 15:00:00.000000

Rationale:
  Cada actualización del modelo Service debe ser detectable como conflicto
  cuando dos transacciones concurrentes la modifican. SQLAlchemy emite
  ``WHERE version = :v`` automáticamente cuando ``version_id_col`` está
  configurado en el modelo y aborta con ``StaleDataError`` si el rowcount
  es cero.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "x2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "x1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "services",
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )


def downgrade() -> None:
    op.drop_column("services", "version")
