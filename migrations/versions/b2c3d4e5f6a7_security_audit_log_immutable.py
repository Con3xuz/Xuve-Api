"""security: audit_logs immutability trigger + ip_address/result columns

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-04-23 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── Columnas nuevas ───────────────────────────────────────────────────────
    op.add_column(
        "audit_logs",
        sa.Column("ip_address", sa.String(length=45), nullable=True),
    )
    op.add_column(
        "audit_logs",
        sa.Column(
            "result",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'success'"),
        ),
    )

    # ── Trigger de inmutabilidad (PostgreSQL) ─────────────────────────────────
    # Ninguna capa de aplicación puede modificar ni borrar un registro una vez
    # escrito. Solo un DBA con acceso directo al cluster puede hacerlo,
    # dejando trazas en los logs del servidor de base de datos.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_audit_log_modification()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION
                'audit_logs records are immutable: direct modification is prohibited';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_immutable
        BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW EXECUTE FUNCTION prevent_audit_log_modification()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_log_modification()")
    op.drop_column("audit_logs", "result")
    op.drop_column("audit_logs", "ip_address")
