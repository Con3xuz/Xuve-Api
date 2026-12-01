from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from infrastructure.models.wallet import (
    Hold,
    Wallet,
    WalletLedger,
    WalletRechargeRequest,
    WalletWithdrawalRequest,
)

_UNSET = object()


class WalletRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_wallet_by_id(
        self,
        *,
        wallet_id: uuid.UUID,
        for_update: bool = False,
    ) -> Wallet | None:
        stmt = select(Wallet).where(Wallet.id == wallet_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_wallet_by_user_id(
        self,
        *,
        user_id: uuid.UUID,
        wallet_type: str = "principal",
        for_update: bool = False,
    ) -> Wallet | None:
        stmt = select(Wallet).where(
            Wallet.user_id == user_id,
            Wallet.wallet_type == wallet_type,
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_wallet(
        self,
        *,
        user_id: uuid.UUID,
        wallet_type: str = "principal",
        currency_code: str = "USD",
        initial_balance: Decimal = Decimal("0"),
        is_active: bool = True,
    ) -> Wallet:
        wallet = Wallet(
            user_id=user_id,
            wallet_type=wallet_type,
            currency_code=currency_code,
            balance=initial_balance,
            is_active=is_active,
        )
        self.session.add(wallet)
        await self.session.flush()
        await self.session.refresh(wallet)
        return wallet

    async def update_wallet_balance(
        self,
        *,
        wallet: Wallet,
        new_balance: Decimal,
    ) -> Wallet:
        wallet.balance = new_balance
        await self.session.flush()
        await self.session.refresh(wallet)
        return wallet

    async def append_ledger_entry(
        self,
        *,
        wallet_id: uuid.UUID,
        entry_type: str,
        amount: Decimal,
        reference_id: str | None = None,
        description: str | None = None,
    ) -> WalletLedger:
        ledger = WalletLedger(
            wallet_id=wallet_id,
            entry_type=entry_type,
            amount=amount,
            reference_id=reference_id,
            description=description,
        )
        self.session.add(ledger)
        await self.session.flush()
        await self.session.refresh(ledger)
        return ledger

    async def create_recharge_request(
        self,
        *,
        wallet_id: uuid.UUID,
        user_id: uuid.UUID,
        amount_bs: Decimal,
        amount_usd: Decimal,
        payment_method: str,
        payment_reference: str,
        idempotency_key: str,
        bank_name: str | None = None,
        phone: str | None = None,
        status: str = "pending_verification",
    ) -> WalletRechargeRequest:
        request = WalletRechargeRequest(
            wallet_id=wallet_id,
            user_id=user_id,
            amount_bs=amount_bs,
            amount_usd=amount_usd,
            payment_method=payment_method,
            payment_reference=payment_reference,
            bank_name=bank_name,
            phone=phone,
            idempotency_key=idempotency_key,
            status=status,
        )
        self.session.add(request)
        await self.session.flush()
        await self.session.refresh(request)
        return request

    async def get_recharge_request_by_id(
        self,
        *,
        request_id: uuid.UUID,
        for_update: bool = False,
    ) -> WalletRechargeRequest | None:
        stmt = select(WalletRechargeRequest).where(WalletRechargeRequest.id == request_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_recharge_request_by_user_idempotency_key(
        self,
        *,
        user_id: uuid.UUID,
        idempotency_key: str,
        for_update: bool = False,
    ) -> WalletRechargeRequest | None:
        stmt = select(WalletRechargeRequest).where(
            WalletRechargeRequest.user_id == user_id,
            WalletRechargeRequest.idempotency_key == idempotency_key,
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_verified_recharge_by_provider_reference(
        self,
        *,
        provider_reference: str,
        bank_name: str | None,
        exclude_request_id: uuid.UUID | None = None,
    ) -> WalletRechargeRequest | None:
        """W-A10: detecta recargas ya aprobadas con la misma combinación
        ``(provider_reference, bank_name)``. Sirve para rechazar reusos del
        mismo comprobante bancario por parte de un usuario malicioso.
        """
        stmt = select(WalletRechargeRequest).where(
            WalletRechargeRequest.provider_reference == provider_reference,
            WalletRechargeRequest.bank_name.is_(bank_name) if bank_name is None else WalletRechargeRequest.bank_name == bank_name,
            WalletRechargeRequest.status == "verified",
        )
        if exclude_request_id is not None:
            stmt = stmt.where(WalletRechargeRequest.id != exclude_request_id)
        stmt = stmt.limit(1)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_recharge_requests_for_user(
        self,
        *,
        user_id: uuid.UUID,
        limit: int = 100,
    ) -> list[WalletRechargeRequest]:
        stmt = (
            select(WalletRechargeRequest)
            .where(WalletRechargeRequest.user_id == user_id)
            .order_by(WalletRechargeRequest.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_recharge_request_status(
        self,
        *,
        request: WalletRechargeRequest,
        status: str,
        provider_reference: str | None = None,
        ledger_entry_id: uuid.UUID | None = None,
        verified_by_user_id: uuid.UUID | None = None,
        rejection_reason: str | None = None,
        resolved_at: datetime | None = None,
    ) -> WalletRechargeRequest:
        request.status = status
        if provider_reference is not None:
            request.provider_reference = provider_reference
        if ledger_entry_id is not None:
            request.ledger_entry_id = ledger_entry_id
        if verified_by_user_id is not None:
            request.verified_by_user_id = verified_by_user_id
        if rejection_reason is not None:
            request.rejection_reason = rejection_reason
        request.resolved_at = resolved_at
        await self.session.flush()
        await self.session.refresh(request)
        return request

    async def create_withdrawal_request(
        self,
        *,
        wallet_id: uuid.UUID,
        user_id: uuid.UUID,
        amount_usd: Decimal,
        bank_name: str,
        phone: str,
        document_id: str,
        description: str | None,
        idempotency_key: str,
        status: str = "pending_approval",
    ) -> WalletWithdrawalRequest:
        request = WalletWithdrawalRequest(
            wallet_id=wallet_id,
            user_id=user_id,
            amount_usd=amount_usd,
            bank_name=bank_name,
            phone=phone,
            document_id=document_id,
            description=description,
            idempotency_key=idempotency_key,
            status=status,
        )
        self.session.add(request)
        await self.session.flush()
        await self.session.refresh(request)
        return request

    async def get_withdrawal_request_by_id(
        self,
        *,
        request_id: uuid.UUID,
        for_update: bool = False,
    ) -> WalletWithdrawalRequest | None:
        stmt = select(WalletWithdrawalRequest).where(WalletWithdrawalRequest.id == request_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_withdrawal_request_by_user_idempotency_key(
        self,
        *,
        user_id: uuid.UUID,
        idempotency_key: str,
        for_update: bool = False,
    ) -> WalletWithdrawalRequest | None:
        stmt = select(WalletWithdrawalRequest).where(
            WalletWithdrawalRequest.user_id == user_id,
            WalletWithdrawalRequest.idempotency_key == idempotency_key,
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_withdrawal_requests_for_user(
        self,
        *,
        user_id: uuid.UUID,
        limit: int = 100,
    ) -> list[WalletWithdrawalRequest]:
        stmt = (
            select(WalletWithdrawalRequest)
            .where(WalletWithdrawalRequest.user_id == user_id)
            .order_by(WalletWithdrawalRequest.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_withdrawal_request(
        self,
        *,
        request: WalletWithdrawalRequest,
        status: str | None = None,
        hold_id: uuid.UUID | None | object = _UNSET,
        ledger_entry_id: uuid.UUID | None | object = _UNSET,
        external_reference: str | None | object = _UNSET,
        approved_by_user_id: uuid.UUID | None | object = _UNSET,
        settled_by_user_id: uuid.UUID | None | object = _UNSET,
        rejection_reason: str | None | object = _UNSET,
        approved_at: datetime | None | object = _UNSET,
        settled_at: datetime | None | object = _UNSET,
        resolved_at: datetime | None | object = _UNSET,
    ) -> WalletWithdrawalRequest:
        if status is not None:
            request.status = status
        if hold_id is not _UNSET:
            request.hold_id = hold_id
        if ledger_entry_id is not _UNSET:
            request.ledger_entry_id = ledger_entry_id
        if external_reference is not _UNSET:
            request.external_reference = external_reference
        if approved_by_user_id is not _UNSET:
            request.approved_by_user_id = approved_by_user_id
        if settled_by_user_id is not _UNSET:
            request.settled_by_user_id = settled_by_user_id
        if rejection_reason is not _UNSET:
            request.rejection_reason = rejection_reason
        if approved_at is not _UNSET:
            request.approved_at = approved_at
        if settled_at is not _UNSET:
            request.settled_at = settled_at
        if resolved_at is not _UNSET:
            request.resolved_at = resolved_at
        await self.session.flush()
        await self.session.refresh(request)
        return request

    async def list_ledger_entries(
        self,
        *,
        wallet_id: uuid.UUID,
        limit: int = 100,
    ) -> list[WalletLedger]:
        stmt = (
            select(WalletLedger)
            .where(WalletLedger.wallet_id == wallet_id)
            .order_by(WalletLedger.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_active_holds_total(self, *, wallet_id: uuid.UUID) -> Decimal:
        stmt = select(func.coalesce(func.sum(Hold.amount), 0)).where(
            Hold.wallet_id == wallet_id,
            Hold.status == "activo",
        )
        result = await self.session.execute(stmt)
        total = result.scalar_one()
        return total if isinstance(total, Decimal) else Decimal(str(total))

    async def create_hold(
        self,
        *,
        wallet_id: uuid.UUID,
        amount: Decimal,
        reason: str | None,
        expires_at: datetime | None = None,
        origin_service: str | None = None,
    ) -> Hold:
        hold = Hold(
            wallet_id=wallet_id,
            amount=amount,
            reason=reason,
            expires_at=expires_at,
            origin_service=origin_service,
            status="activo",
        )
        self.session.add(hold)
        await self.session.flush()
        await self.session.refresh(hold)
        return hold

    async def get_active_hold_by_reference(
        self,
        *,
        wallet_id: uuid.UUID,
        reference_id: str,
        for_update: bool = False,
    ) -> Hold | None:
        pattern = f"%| ref:{reference_id}"
        stmt = (
            select(Hold)
            .where(
                Hold.wallet_id == wallet_id,
                Hold.status == "activo",
                Hold.reason.like(pattern),
            )
            .order_by(Hold.created_at.desc())
            .limit(1)
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_holds(
        self,
        *,
        wallet_id: uuid.UUID,
        active_only: bool = False,
        limit: int = 100,
    ) -> list[Hold]:
        stmt = select(Hold).where(Hold.wallet_id == wallet_id)
        if active_only:
            stmt = stmt.where(Hold.status == "activo")
        stmt = stmt.order_by(Hold.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_hold_by_id(
        self,
        *,
        hold_id: uuid.UUID,
        for_update: bool = False,
    ) -> Hold | None:
        stmt = select(Hold).where(Hold.id == hold_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update_hold_status(
        self,
        *,
        hold: Hold,
        status: str,
        resolved_at: datetime | None = None,
    ) -> Hold:
        hold.status = status
        hold.resolved_at = resolved_at
        await self.session.flush()
        await self.session.refresh(hold)
        return hold
