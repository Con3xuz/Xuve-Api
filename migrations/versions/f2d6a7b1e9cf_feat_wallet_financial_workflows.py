"""feat: wallet financial workflows

Revision ID: f2d6a7b1e9cf
Revises: dd9bfeb4d168
Create Date: 2026-04-16 14:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f2d6a7b1e9cf"
down_revision: Union[str, Sequence[str], None] = "dd9bfeb4d168"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "wallet_recharge_requests",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("wallet_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'pending_verification'"),
            nullable=False,
        ),
        sa.Column("amount_bs", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("amount_usd", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("payment_method", sa.String(length=40), nullable=False),
        sa.Column("payment_reference", sa.String(length=120), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("provider_reference", sa.String(length=120), nullable=True),
        sa.Column("ledger_entry_id", sa.UUID(), nullable=True),
        sa.Column("verified_by_user_id", sa.UUID(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount_bs > 0",
            name="ck_wallet_recharge_requests_amount_bs_positive",
        ),
        sa.CheckConstraint(
            "amount_usd > 0",
            name="ck_wallet_recharge_requests_amount_usd_positive",
        ),
        sa.CheckConstraint(
            "status IN ('pending_verification', 'verified', 'rejected', 'cancelled')",
            name="ck_wallet_recharge_requests_status",
        ),
        sa.ForeignKeyConstraint(["ledger_entry_id"], ["wallet_ledger.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["verified_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["wallet_id"], ["wallets.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "ledger_entry_id",
            name="uq_wallet_recharge_requests_ledger_entry_id",
        ),
        sa.UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_wallet_recharge_requests_user_idempotency",
        ),
    )
    op.create_index(
        "ix_wallet_recharge_requests_status_created_at",
        "wallet_recharge_requests",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_wallet_recharge_requests_user_id_created_at",
        "wallet_recharge_requests",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "wallet_withdrawal_requests",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("wallet_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'pending_approval'"),
            nullable=False,
        ),
        sa.Column("amount_usd", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("bank_name", sa.String(length=120), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("document_id", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("hold_id", sa.UUID(), nullable=True),
        sa.Column("ledger_entry_id", sa.UUID(), nullable=True),
        sa.Column("external_reference", sa.String(length=120), nullable=True),
        sa.Column("approved_by_user_id", sa.UUID(), nullable=True),
        sa.Column("settled_by_user_id", sa.UUID(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount_usd > 0",
            name="ck_wallet_withdrawal_requests_amount_usd_positive",
        ),
        sa.CheckConstraint(
            "status IN ('pending_approval', 'approved', 'processing', 'paid', 'rejected', 'cancelled')",
            name="ck_wallet_withdrawal_requests_status",
        ),
        sa.ForeignKeyConstraint(["approved_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["hold_id"], ["holds.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["ledger_entry_id"], ["wallet_ledger.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["settled_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["wallet_id"], ["wallets.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "hold_id",
            name="uq_wallet_withdrawal_requests_hold_id",
        ),
        sa.UniqueConstraint(
            "ledger_entry_id",
            name="uq_wallet_withdrawal_requests_ledger_entry_id",
        ),
        sa.UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_wallet_withdrawal_requests_user_idempotency",
        ),
    )
    op.create_index(
        "ix_wallet_withdrawal_requests_status_created_at",
        "wallet_withdrawal_requests",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_wallet_withdrawal_requests_user_id_created_at",
        "wallet_withdrawal_requests",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "ix_wallet_withdrawal_requests_user_id_created_at",
        table_name="wallet_withdrawal_requests",
    )
    op.drop_index(
        "ix_wallet_withdrawal_requests_status_created_at",
        table_name="wallet_withdrawal_requests",
    )
    op.drop_table("wallet_withdrawal_requests")

    op.drop_index(
        "ix_wallet_recharge_requests_user_id_created_at",
        table_name="wallet_recharge_requests",
    )
    op.drop_index(
        "ix_wallet_recharge_requests_status_created_at",
        table_name="wallet_recharge_requests",
    )
    op.drop_table("wallet_recharge_requests")
