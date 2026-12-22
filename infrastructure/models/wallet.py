import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from infrastructure.database import Base


class Wallet(Base):
    __tablename__ = "wallets"
    __table_args__ = (
        CheckConstraint("balance >= 0", name="ck_wallets_balance_non_negative"),
        UniqueConstraint("user_id", "wallet_type", name="uq_wallets_user_wallet_type"),
        Index("ix_wallets_user_id", "user_id"),
        Index("ix_wallets_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    wallet_type: Mapped[str] = mapped_column(String(32), nullable=False)
    currency_code: Mapped[str] = mapped_column(
        String(3), nullable=False, server_default=text("'USD'")
    )
    balance: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, server_default=text("0")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    ledger_entries: Mapped[list["WalletLedger"]] = relationship(
        back_populates="wallet",
        passive_deletes=True,
    )
    holds: Mapped[list["Hold"]] = relationship(
        back_populates="wallet",
        passive_deletes=True,
    )
    recharge_requests: Mapped[list["WalletRechargeRequest"]] = relationship(
        back_populates="wallet",
        passive_deletes=True,
    )
    withdrawal_requests: Mapped[list["WalletWithdrawalRequest"]] = relationship(
        back_populates="wallet",
        passive_deletes=True,
    )
    subscriptions: Mapped[list["Subscription"]] = relationship(
        back_populates="wallet",
        passive_deletes=True,
    )


class WalletLedger(Base):
    __tablename__ = "wallet_ledger"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="ck_wallet_ledger_amount_non_zero"),
        Index("ix_wallet_ledger_wallet_id_created_at", "wallet_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    wallet_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    reference_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    wallet: Mapped["Wallet"] = relationship(back_populates="ledger_entries")


class Hold(Base):
    __tablename__ = "holds"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_holds_amount_positive"),
        CheckConstraint(
            "status IN ('activo', 'capturado', 'liberado', 'cancelado')",
            name="ck_holds_status",
        ),
        Index("ix_holds_wallet_id_status", "wallet_id", "status"),
        Index("ix_holds_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    wallet_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'activo'")
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin_service: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    wallet: Mapped["Wallet"] = relationship(back_populates="holds")

class WalletRechargeRequest(Base):
    __tablename__ = "wallet_recharge_requests"
    __table_args__ = (
        CheckConstraint(
            "amount_bs > 0",
            name="ck_wallet_recharge_requests_amount_bs_positive",
        ),
        CheckConstraint(
            "amount_usd > 0",
            name="ck_wallet_recharge_requests_amount_usd_positive",
        ),
        CheckConstraint(
            "status IN ('pending_verification', 'verified', 'rejected', 'cancelled')",
            name="ck_wallet_recharge_requests_status",
        ),
        UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_wallet_recharge_requests_user_idempotency",
        ),
        UniqueConstraint(
            "ledger_entry_id",
            name="uq_wallet_recharge_requests_ledger_entry_id",
        ),
        Index(
            "ix_wallet_recharge_requests_status_created_at",
            "status",
            "created_at",
        ),
        Index(
            "ix_wallet_recharge_requests_user_id_created_at",
            "user_id",
            "created_at",
        ),
        Index("ix_wallet_recharge_requests_wallet_id", "wallet_id"),
        Index("ix_wallet_recharge_requests_verified_by_user_id", "verified_by_user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    wallet_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'pending_verification'")
    )
    amount_bs: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    payment_method: Mapped[str] = mapped_column(String(40), nullable=False)
    payment_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    bank_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    provider_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wallet_ledger.id", ondelete="RESTRICT"),
        nullable=True,
    )
    verified_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    wallet: Mapped["Wallet"] = relationship(back_populates="recharge_requests")
    ledger_entry: Mapped["WalletLedger | None"] = relationship()


class WalletWithdrawalRequest(Base):
    __tablename__ = "wallet_withdrawal_requests"
    __table_args__ = (
        CheckConstraint(
            "amount_usd > 0",
            name="ck_wallet_withdrawal_requests_amount_usd_positive",
        ),
        CheckConstraint(
            "status IN ('pending_approval', 'approved', 'processing', 'paid', 'rejected', 'cancelled')",
            name="ck_wallet_withdrawal_requests_status",
        ),
        UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_wallet_withdrawal_requests_user_idempotency",
        ),
        UniqueConstraint(
            "hold_id",
            name="uq_wallet_withdrawal_requests_hold_id",
        ),
        UniqueConstraint(
            "ledger_entry_id",
            name="uq_wallet_withdrawal_requests_ledger_entry_id",
        ),
        Index(
            "ix_wallet_withdrawal_requests_status_created_at",
            "status",
            "created_at",
        ),
        Index(
            "ix_wallet_withdrawal_requests_user_id_created_at",
            "user_id",
            "created_at",
        ),
        Index("ix_wallet_withdrawal_requests_wallet_id", "wallet_id"),
        Index("ix_wallet_withdrawal_requests_approved_by_user_id", "approved_by_user_id"),
        Index("ix_wallet_withdrawal_requests_settled_by_user_id", "settled_by_user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    wallet_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'pending_approval'")
    )
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    document_id: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    hold_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("holds.id", ondelete="RESTRICT"),
        nullable=True,
    )
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wallet_ledger.id", ondelete="RESTRICT"),
        nullable=True,
    )
    external_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    settled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    wallet: Mapped["Wallet"] = relationship(back_populates="withdrawal_requests")
    hold: Mapped["Hold | None"] = relationship()
    ledger_entry: Mapped["WalletLedger | None"] = relationship()


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('activa', 'pausada', 'cancelada', 'vencida')",
            name="ck_subscriptions_status",
        ),
        CheckConstraint("amount >= 0", name="ck_subscriptions_amount_non_negative"),
        Index("ix_subscriptions_user_id_status", "user_id", "status"),
        Index("ix_subscriptions_wallet_id", "wallet_id"),
        Index("ix_subscriptions_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=True,
    )
    plan_code: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'activa'")
    )
    amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, server_default=text("0")
    )
    billing_cycle: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'diaria'")
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    next_billing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    wallet: Mapped["Wallet | None"] = relationship(back_populates="subscriptions")
    history: Mapped[list["SubscriptionHistory"]] = relationship(
        back_populates="subscription",
        cascade="all, delete-orphan",
    )


class SubscriptionHistory(Base):
    __tablename__ = "subscription_history"
    __table_args__ = (
        Index(
            "ix_subscription_history_subscription_id_created_at",
            "subscription_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("subscriptions.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    old_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    subscription: Mapped["Subscription"] = relationship(back_populates="history")
