from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from infrastructure.models.wallet import (
    Hold,
    Wallet,
    WalletLedger,
    WalletRechargeRequest,
    WalletWithdrawalRequest,
)
from infrastructure.repositories.audit_log_repository import AuditLogRepository
from infrastructure.repositories.wallet_repository import WalletRepository
from utils.observability import get_logger, log_event
from utils.pii_mask import mask_account, mask_document_id, mask_phone

MONEY_QUANT = Decimal("0.01")
EXCEPTIONAL_WITHDRAW_THRESHOLD = Decimal("500.00")
RECHARGE_STATUS_PENDING = "pending_verification"
RECHARGE_STATUS_VERIFIED = "verified"
RECHARGE_STATUS_REJECTED = "rejected"
RECHARGE_STATUS_CANCELLED = "cancelled"
WITHDRAWAL_STATUS_PENDING = "pending_approval"
WITHDRAWAL_STATUS_APPROVED = "approved"
WITHDRAWAL_STATUS_PROCESSING = "processing"
WITHDRAWAL_STATUS_PAID = "paid"
WITHDRAWAL_STATUS_REJECTED = "rejected"
WITHDRAWAL_STATUS_CANCELLED = "cancelled"

STATUS_DB_TO_API = {
    "activo": "active",
    "capturado": "charged",
    "liberado": "released",
    "cancelado": "cancelled",
}
logger = get_logger(__name__)


class WalletServiceError(Exception):
    """Base wallet service exception."""


class WalletNotFoundError(WalletServiceError):
    pass


class InvalidAmountError(WalletServiceError):
    pass


class InsufficientFundsError(WalletServiceError):
    def __init__(self, *, available: Decimal):
        self.available = available
        super().__init__(f"Saldo disponible insuficiente. Disponible: ${available:.2f}")


class HoldNotFoundError(WalletServiceError):
    pass


class HoldStateError(WalletServiceError):
    pass

class FinancialOperationNotFoundError(WalletServiceError):
    pass


class InvalidOperationStateError(WalletServiceError):
    pass


class IdempotencyConflictError(WalletServiceError):
    pass


class WalletService:
    def __init__(
        self,
        session: AsyncSession,
        wallet_repository: WalletRepository,
        audit_log_repository: AuditLogRepository | None = None,
    ):
        self.session = session
        self.wallet_repository = wallet_repository
        self.audit_log_repository = audit_log_repository or AuditLogRepository(session)

    async def initialize_wallet(
        self,
        *,
        user_id: str,
        wallet_type: str = "principal",
        currency_code: str = "USD",
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        created = False
        try:
            await self._acquire_user_wallet_lock(user_uuid)
            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
                for_update=True,
            )
            if not wallet:
                wallet = await self.wallet_repository.create_wallet(
                    user_id=user_uuid,
                    wallet_type=wallet_type,
                    currency_code=currency_code,
                    initial_balance=Decimal("0.00"),
                )
                created = True
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise

        return {"wallet": self._serialize_wallet(wallet), "created": created}

    async def get_balance(
        self,
        *,
        user_id: str,
        wallet_type: str = "principal",
        auto_initialize: bool = True,
    ) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        wallet = await self.wallet_repository.get_wallet_by_user_id(
            user_id=user_uuid,
            wallet_type=wallet_type,
        )

        if not wallet and auto_initialize:
            await self.initialize_wallet(
                user_id=user_id,
                wallet_type=wallet_type,
                currency_code="USD",
            )
            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
            )

        if not wallet:
            raise WalletNotFoundError("Wallet no encontrada")

        held_total = await self.wallet_repository.get_active_holds_total(wallet_id=wallet.id)
        available = self._money(wallet.balance - held_total)
        return {
            "wallet_id": str(wallet.id),
            "balance": float(wallet.balance),
            "currency": wallet.currency_code,
            "wallet_type": wallet.wallet_type,
            "held": float(held_total),
            "available": float(available),
        }

    async def add_funds(
        self,
        *,
        user_id: str,
        amount_usd: float | Decimal,
        payment_method: str,
        reference: str,
        wallet_type: str = "principal",
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        return await self.credit_wallet(
            user_id=user_id,
            amount_usd=amount_usd,
            entry_type="RECHARGE",
            description=f"Recarga via {payment_method}",
            reference=reference,
            wallet_type=wallet_type,
            auto_commit=auto_commit,
        )

    async def request_recharge(
        self,
        *,
        user_id: str,
        amount_bs: float | Decimal,
        exchange_rate: float | Decimal,
        payment_method: str,
        payment_reference: str,
        idempotency_key: str,
        bank_name: str | None = None,
        phone: str | None = None,
        wallet_type: str = "principal",
        actor_ip: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        amount_bs_decimal = self._money(amount_bs)
        if amount_bs_decimal <= 0:
            raise InvalidAmountError("Monto de recarga inválido")

        rate = Decimal(str(exchange_rate))
        if rate <= 0:
            raise InvalidAmountError("Tasa de cambio inválida")

        normalized_idempotency_key = idempotency_key.strip()
        if not normalized_idempotency_key:
            raise WalletServiceError("Idempotency-Key requerido")

        amount_usd = self._money(amount_bs_decimal / rate)
        if amount_usd <= 0:
            raise InvalidAmountError("Monto de recarga inválido")

        user_uuid = self._parse_uuid(user_id)
        try:
            existing = await self.wallet_repository.get_recharge_request_by_user_idempotency_key(
                user_id=user_uuid,
                idempotency_key=normalized_idempotency_key,
                for_update=True,
            )
            if existing:
                if (
                    self._money(existing.amount_bs) != amount_bs_decimal
                    or existing.payment_method != payment_method
                    or existing.payment_reference != payment_reference
                    or existing.bank_name != bank_name
                    or existing.phone != phone
                ):
                    raise IdempotencyConflictError(
                        "Idempotency-Key ya utilizado con un payload distinto"
                    )
                # W-A8: si la solicitud original ya quedó en un estado
                # terminal de fracaso, no permitir replays — el cliente
                # debe iniciar una nueva con un Idempotency-Key fresco.
                if existing.status in {RECHARGE_STATUS_REJECTED, RECHARGE_STATUS_CANCELLED}:
                    raise IdempotencyConflictError(
                        f"Solicitud previa en estado terminal '{existing.status}'. "
                        "Use un Idempotency-Key nuevo."
                    )
                log_event(
                    logger,
                    "wallet.recharge.idempotent_replay",
                    user_id=user_id,
                    recharge_id=str(existing.id),
                    status=existing.status,
                )
                return {
                    "recharge": self._serialize_recharge_request(existing, mask_pii=True),
                    "idempotent_replay": True,
                    "credited": existing.status == RECHARGE_STATUS_VERIFIED,
                }

            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
                for_update=True,
            )
            if not wallet:
                wallet = await self.wallet_repository.create_wallet(
                    user_id=user_uuid,
                    wallet_type=wallet_type,
                    currency_code="USD",
                    initial_balance=Decimal("0.00"),
                )

            recharge_request = await self.wallet_repository.create_recharge_request(
                wallet_id=wallet.id,
                user_id=user_uuid,
                amount_bs=amount_bs_decimal,
                amount_usd=amount_usd,
                payment_method=payment_method,
                payment_reference=payment_reference,
                bank_name=bank_name,
                phone=phone,
                idempotency_key=normalized_idempotency_key,
                status=RECHARGE_STATUS_PENDING,
            )
            await self.audit_log_repository.create_log(
                actor_id=user_uuid,
                action="wallet_recharge_requested",
                target_entity="wallet_recharge_request",
                target_id=recharge_request.id,
                ip_address=actor_ip,
                result="success",
                details={
                    "wallet_id": str(wallet.id),
                    "amount_bs": float(amount_bs_decimal),
                    "amount_usd": float(amount_usd),
                    "payment_method": payment_method,
                    "payment_reference": payment_reference,
                    "bank_name": bank_name or "",
                    "phone": phone or "",
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.recharge.requested",
            user_id=user_id,
            recharge_id=str(recharge_request.id),
            amount_usd=float(amount_usd),
            status=recharge_request.status,
        )

        return {
            "recharge": self._serialize_recharge_request(recharge_request, mask_pii=True),
            "idempotent_replay": False,
            "credited": False,
        }

    async def approve_recharge(
        self,
        *,
        recharge_request_id: str,
        actor_user_id: str,
        provider_reference: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        request_uuid = self._parse_uuid(recharge_request_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        now = datetime.now(timezone.utc)

        # W-A10: ``provider_reference`` es obligatorio para acreditar fondos.
        # Sin él no podemos detectar si el mismo comprobante bancario se está
        # reutilizando para inflar saldos en múltiples recargas.
        normalized_provider_reference = (provider_reference or "").strip()
        if not normalized_provider_reference:
            raise InvalidOperationStateError(
                "provider_reference es obligatorio para aprobar una recarga"
            )

        try:
            recharge_request = await self.wallet_repository.get_recharge_request_by_id(
                request_id=request_uuid,
                for_update=True,
            )
            if not recharge_request:
                raise FinancialOperationNotFoundError("Recarga no encontrada")

            if recharge_request.status == RECHARGE_STATUS_VERIFIED:
                log_event(
                    logger,
                    "wallet.recharge.approve_replay",
                    actor_user_id=actor_user_id,
                    recharge_id=str(recharge_request.id),
                    status=recharge_request.status,
                )
                return {
                    "recharge": self._serialize_recharge_request(recharge_request),
                    "idempotent_replay": True,
                }
            if recharge_request.status != RECHARGE_STATUS_PENDING:
                raise InvalidOperationStateError(
                    f"No se puede aprobar una recarga en estado '{recharge_request.status}'"
                )

            # W-A10: rechazar si la combinación (provider_reference, bank_name)
            # ya fue acreditada previamente — un mismo comprobante bancario no
            # puede generar dos depósitos en la wallet.
            duplicate = await self.wallet_repository.get_verified_recharge_by_provider_reference(
                provider_reference=normalized_provider_reference,
                bank_name=recharge_request.bank_name,
                exclude_request_id=recharge_request.id,
            )
            if duplicate is not None:
                log_event(
                    logger,
                    "wallet.recharge.duplicate_provider_reference",
                    actor_user_id=actor_user_id,
                    recharge_id=str(recharge_request.id),
                    duplicate_recharge_id=str(duplicate.id),
                    provider_reference=normalized_provider_reference,
                    bank_name=recharge_request.bank_name or "",
                )
                raise IdempotencyConflictError(
                    "El comprobante (provider_reference, bank_name) ya fue acreditado "
                    "en una recarga aprobada previamente"
                )

            credit_result = await self.credit_wallet(
                user_id=str(recharge_request.user_id),
                amount_usd=recharge_request.amount_usd,
                entry_type="RECHARGE_VERIFIED",
                description=f"Recarga verificada via {recharge_request.payment_method}",
                reference=str(recharge_request.id),
                auto_commit=False,
            )
            ledger_entry_uuid = self._parse_uuid(
                credit_result["ledger_entry"]["transaction_id"]
            )
            recharge_request = await self.wallet_repository.update_recharge_request_status(
                request=recharge_request,
                status=RECHARGE_STATUS_VERIFIED,
                provider_reference=normalized_provider_reference,
                ledger_entry_id=ledger_entry_uuid,
                verified_by_user_id=actor_uuid,
                rejection_reason="",
                resolved_at=now,
            )
            await self.audit_log_repository.create_log(
                actor_id=actor_uuid,
                action="wallet_recharge_verified",
                target_entity="wallet_recharge_request",
                target_id=recharge_request.id,
                details={
                    "wallet_id": str(recharge_request.wallet_id),
                    "amount_usd": float(recharge_request.amount_usd),
                    "ledger_entry_id": str(ledger_entry_uuid),
                    "provider_reference": normalized_provider_reference,
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.recharge.approved",
            actor_user_id=actor_user_id,
            recharge_id=str(recharge_request.id),
            amount_usd=float(recharge_request.amount_usd),
            status=recharge_request.status,
        )

        return {
            "recharge": self._serialize_recharge_request(recharge_request),
            "wallet": credit_result["wallet"],
            "ledger_entry": credit_result["ledger_entry"],
            "idempotent_replay": False,
        }

    async def reject_recharge(
        self,
        *,
        recharge_request_id: str,
        actor_user_id: str,
        reason: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        request_uuid = self._parse_uuid(recharge_request_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        now = datetime.now(timezone.utc)

        try:
            recharge_request = await self.wallet_repository.get_recharge_request_by_id(
                request_id=request_uuid,
                for_update=True,
            )
            if not recharge_request:
                raise FinancialOperationNotFoundError("Recarga no encontrada")

            if recharge_request.status == RECHARGE_STATUS_REJECTED:
                log_event(
                    logger,
                    "wallet.recharge.reject_replay",
                    actor_user_id=actor_user_id,
                    recharge_id=str(recharge_request.id),
                    status=recharge_request.status,
                )
                return {
                    "recharge": self._serialize_recharge_request(recharge_request),
                    "idempotent_replay": True,
                }
            if recharge_request.status != RECHARGE_STATUS_PENDING:
                raise InvalidOperationStateError(
                    f"No se puede rechazar una recarga en estado '{recharge_request.status}'"
                )

            recharge_request = await self.wallet_repository.update_recharge_request_status(
                request=recharge_request,
                status=RECHARGE_STATUS_REJECTED,
                rejection_reason=(reason or "").strip(),
                resolved_at=now,
            )
            await self.audit_log_repository.create_log(
                actor_id=actor_uuid,
                action="wallet_recharge_rejected",
                target_entity="wallet_recharge_request",
                target_id=recharge_request.id,
                details={
                    "wallet_id": str(recharge_request.wallet_id),
                    "amount_usd": float(recharge_request.amount_usd),
                    "reason": (reason or "").strip(),
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.recharge.rejected",
            actor_user_id=actor_user_id,
            recharge_id=str(recharge_request.id),
            status=recharge_request.status,
            reason=(reason or "").strip(),
        )

        return {
            "recharge": self._serialize_recharge_request(recharge_request),
            "idempotent_replay": False,
        }

    async def list_recharge_requests(
        self,
        *,
        user_id: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        user_uuid = self._parse_uuid(user_id)
        requests = await self.wallet_repository.list_recharge_requests_for_user(
            user_id=user_uuid,
            limit=limit,
        )
        return [self._serialize_recharge_request(item, mask_pii=True) for item in requests]

    async def request_withdrawal(
        self,
        *,
        user_id: str,
        amount_usd: float | Decimal,
        bank_name: str,
        phone: str,
        document_id: str,
        description: str,
        idempotency_key: str,
        wallet_type: str = "principal",
        actor_ip: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        amount = self._money(amount_usd)
        if amount <= 0:
            raise InvalidAmountError("Monto de retiro inválido")

        normalized_idempotency_key = idempotency_key.strip()
        if not normalized_idempotency_key:
            raise WalletServiceError("Idempotency-Key requerido")

        user_uuid = self._parse_uuid(user_id)
        try:
            existing = await self.wallet_repository.get_withdrawal_request_by_user_idempotency_key(
                user_id=user_uuid,
                idempotency_key=normalized_idempotency_key,
                for_update=True,
            )
            if existing:
                if (
                    self._money(existing.amount_usd) != amount
                    or existing.bank_name != bank_name
                    or existing.phone != phone
                    or existing.document_id != document_id
                ):
                    raise IdempotencyConflictError(
                        "Idempotency-Key ya utilizado con un payload distinto"
                    )
                log_event(
                    logger,
                    "wallet.withdrawal.idempotent_replay",
                    user_id=user_id,
                    withdrawal_id=str(existing.id),
                    status=existing.status,
                )
                return {
                    "withdrawal": self._serialize_withdrawal_request(existing, mask_pii=True),
                    "idempotent_replay": True,
                }

            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
                for_update=True,
            )
            if not wallet:
                raise WalletNotFoundError("Wallet no encontrada")

            held_total = await self.wallet_repository.get_active_holds_total(wallet_id=wallet.id)
            available = self._money(wallet.balance - held_total)
            if available < amount:
                raise InsufficientFundsError(available=available)

            withdrawal_request = await self.wallet_repository.create_withdrawal_request(
                wallet_id=wallet.id,
                user_id=user_uuid,
                amount_usd=amount,
                bank_name=bank_name,
                phone=phone,
                document_id=document_id,
                description=description,
                idempotency_key=normalized_idempotency_key,
                status=WITHDRAWAL_STATUS_PENDING,
            )
            hold = await self.wallet_repository.create_hold(
                wallet_id=wallet.id,
                amount=amount,
                reason=f"withdrawal_request | ref:{withdrawal_request.id}",
            )
            withdrawal_request = await self.wallet_repository.update_withdrawal_request(
                request=withdrawal_request,
                hold_id=hold.id,
            )
            # W-A9: alerta a admin para retiros excepcionales (>= $500 USD).
            # Doble revisión humana antes de aprobar evita que un token JWT
            # comprometido drene cuentas con saldos altos.
            if amount >= EXCEPTIONAL_WITHDRAW_THRESHOLD:
                await self._notify_admins_exceptional_withdrawal(
                    withdrawal_id=str(withdrawal_request.id),
                    user_id=user_id,
                    amount_usd=amount,
                )
            await self.audit_log_repository.create_log(
                actor_id=user_uuid,
                action="wallet_withdrawal_requested",
                target_entity="wallet_withdrawal_request",
                target_id=withdrawal_request.id,
                ip_address=actor_ip,
                result="success",
                details={
                    "wallet_id": str(wallet.id),
                    "amount_usd": float(amount),
                    "hold_id": str(hold.id),
                    "bank_name": bank_name,
                    "phone": mask_phone(phone),
                    "document_id": mask_document_id(document_id),
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.withdrawal.requested",
            user_id=user_id,
            withdrawal_id=str(withdrawal_request.id),
            amount_usd=float(amount),
            status=withdrawal_request.status,
            hold_id=str(hold.id),
        )

        return {
            "withdrawal": self._serialize_withdrawal_request(withdrawal_request, mask_pii=True),
            "hold": self._serialize_hold(hold, user_id),
            "available_after_hold": float(self._money(available - amount)),
            "idempotent_replay": False,
        }

    async def approve_withdrawal(
        self,
        *,
        withdrawal_request_id: str,
        actor_user_id: str,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        request_uuid = self._parse_uuid(withdrawal_request_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        now = datetime.now(timezone.utc)

        try:
            withdrawal_request = await self.wallet_repository.get_withdrawal_request_by_id(
                request_id=request_uuid,
                for_update=True,
            )
            if not withdrawal_request:
                raise FinancialOperationNotFoundError("Retiro no encontrado")

            if withdrawal_request.status == WITHDRAWAL_STATUS_APPROVED:
                log_event(
                    logger,
                    "wallet.withdrawal.approve_replay",
                    actor_user_id=actor_user_id,
                    withdrawal_id=str(withdrawal_request.id),
                    status=withdrawal_request.status,
                )
                return {
                    "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
                    "idempotent_replay": True,
                }
            if withdrawal_request.status != WITHDRAWAL_STATUS_PENDING:
                raise InvalidOperationStateError(
                    f"No se puede aprobar un retiro en estado '{withdrawal_request.status}'"
                )

            withdrawal_request = await self.wallet_repository.update_withdrawal_request(
                request=withdrawal_request,
                status=WITHDRAWAL_STATUS_APPROVED,
                approved_by_user_id=actor_uuid,
                approved_at=now,
            )
            await self.audit_log_repository.create_log(
                actor_id=actor_uuid,
                action="wallet_withdrawal_approved",
                target_entity="wallet_withdrawal_request",
                target_id=withdrawal_request.id,
                details={
                    "wallet_id": str(withdrawal_request.wallet_id),
                    "amount_usd": float(withdrawal_request.amount_usd),
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.withdrawal.approved",
            actor_user_id=actor_user_id,
            withdrawal_id=str(withdrawal_request.id),
            amount_usd=float(withdrawal_request.amount_usd),
            status=withdrawal_request.status,
        )

        return {
            "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
            "idempotent_replay": False,
        }

    async def mark_withdrawal_processing(
        self,
        *,
        withdrawal_request_id: str,
        actor_user_id: str,
        external_reference: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        request_uuid = self._parse_uuid(withdrawal_request_id)
        actor_uuid = self._parse_uuid(actor_user_id)

        try:
            withdrawal_request = await self.wallet_repository.get_withdrawal_request_by_id(
                request_id=request_uuid,
                for_update=True,
            )
            if not withdrawal_request:
                raise FinancialOperationNotFoundError("Retiro no encontrado")

            if withdrawal_request.status == WITHDRAWAL_STATUS_PROCESSING:
                log_event(
                    logger,
                    "wallet.withdrawal.processing_replay",
                    actor_user_id=actor_user_id,
                    withdrawal_id=str(withdrawal_request.id),
                    status=withdrawal_request.status,
                )
                return {
                    "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
                    "idempotent_replay": True,
                }
            if withdrawal_request.status != WITHDRAWAL_STATUS_APPROVED:
                raise InvalidOperationStateError(
                    "Solo retiros aprobados pueden pasar a processing"
                )

            withdrawal_request = await self.wallet_repository.update_withdrawal_request(
                request=withdrawal_request,
                status=WITHDRAWAL_STATUS_PROCESSING,
                external_reference=external_reference or withdrawal_request.external_reference,
            )
            await self.audit_log_repository.create_log(
                actor_id=actor_uuid,
                action="wallet_withdrawal_processing",
                target_entity="wallet_withdrawal_request",
                target_id=withdrawal_request.id,
                details={
                    "wallet_id": str(withdrawal_request.wallet_id),
                    "amount_usd": float(withdrawal_request.amount_usd),
                    "external_reference": external_reference or "",
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.withdrawal.marked_processing",
            actor_user_id=actor_user_id,
            withdrawal_id=str(withdrawal_request.id),
            amount_usd=float(withdrawal_request.amount_usd),
            status=withdrawal_request.status,
            external_reference=withdrawal_request.external_reference,
        )

        return {
            "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
            "idempotent_replay": False,
        }

    async def settle_withdrawal(
        self,
        *,
        withdrawal_request_id: str,
        actor_user_id: str,
        external_reference: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        request_uuid = self._parse_uuid(withdrawal_request_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        now = datetime.now(timezone.utc)

        try:
            withdrawal_request = await self.wallet_repository.get_withdrawal_request_by_id(
                request_id=request_uuid,
                for_update=True,
            )
            if not withdrawal_request:
                raise FinancialOperationNotFoundError("Retiro no encontrado")

            if withdrawal_request.status == WITHDRAWAL_STATUS_PAID:
                log_event(
                    logger,
                    "wallet.withdrawal.settle_replay",
                    actor_user_id=actor_user_id,
                    withdrawal_id=str(withdrawal_request.id),
                    status=withdrawal_request.status,
                )
                return {
                    "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
                    "idempotent_replay": True,
                }
            if withdrawal_request.status not in {
                WITHDRAWAL_STATUS_APPROVED,
                WITHDRAWAL_STATUS_PROCESSING,
            }:
                raise InvalidOperationStateError(
                    f"No se puede liquidar un retiro en estado '{withdrawal_request.status}'"
                )
            if not withdrawal_request.hold_id:
                raise InvalidOperationStateError(
                    "El retiro no tiene hold asociado para conciliación"
                )

            hold_capture = await self.charge_hold(
                hold_id=str(withdrawal_request.hold_id),
                amount_usd=withdrawal_request.amount_usd,
                actor_user_id=actor_user_id,
                is_admin_action=False,
                auto_commit=False,
            )
            ledger_entry_uuid = self._parse_uuid(hold_capture["ledger_entry"]["transaction_id"])
            withdrawal_request = await self.wallet_repository.update_withdrawal_request(
                request=withdrawal_request,
                status=WITHDRAWAL_STATUS_PAID,
                ledger_entry_id=ledger_entry_uuid,
                settled_by_user_id=actor_uuid,
                settled_at=now,
                resolved_at=now,
                external_reference=external_reference or withdrawal_request.external_reference,
            )
            await self.audit_log_repository.create_log(
                actor_id=actor_uuid,
                action="wallet_withdrawal_settled",
                target_entity="wallet_withdrawal_request",
                target_id=withdrawal_request.id,
                details={
                    "wallet_id": str(withdrawal_request.wallet_id),
                    "amount_usd": float(withdrawal_request.amount_usd),
                    "hold_id": str(withdrawal_request.hold_id),
                    "ledger_entry_id": str(ledger_entry_uuid),
                    "external_reference": external_reference or "",
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.withdrawal.settled",
            actor_user_id=actor_user_id,
            withdrawal_id=str(withdrawal_request.id),
            amount_usd=float(withdrawal_request.amount_usd),
            status=withdrawal_request.status,
            external_reference=withdrawal_request.external_reference,
        )

        return {
            "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
            "ledger_entry": hold_capture["ledger_entry"],
            "wallet": hold_capture["wallet"],
            "idempotent_replay": False,
        }

    async def reject_withdrawal(
        self,
        *,
        withdrawal_request_id: str,
        actor_user_id: str,
        reason: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        request_uuid = self._parse_uuid(withdrawal_request_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        now = datetime.now(timezone.utc)
        hold_release = None

        try:
            withdrawal_request = await self.wallet_repository.get_withdrawal_request_by_id(
                request_id=request_uuid,
                for_update=True,
            )
            if not withdrawal_request:
                raise FinancialOperationNotFoundError("Retiro no encontrado")

            if withdrawal_request.status == WITHDRAWAL_STATUS_REJECTED:
                log_event(
                    logger,
                    "wallet.withdrawal.reject_replay",
                    actor_user_id=actor_user_id,
                    withdrawal_id=str(withdrawal_request.id),
                    status=withdrawal_request.status,
                )
                return {
                    "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
                    "idempotent_replay": True,
                }
            if withdrawal_request.status == WITHDRAWAL_STATUS_PAID:
                raise InvalidOperationStateError("No se puede rechazar un retiro ya liquidado")
            if withdrawal_request.status == WITHDRAWAL_STATUS_CANCELLED:
                raise InvalidOperationStateError("No se puede rechazar un retiro cancelado")

            if withdrawal_request.hold_id:
                try:
                    hold_release = await self.release_hold(
                        user_id=str(withdrawal_request.user_id),
                        hold_id=str(withdrawal_request.hold_id),
                        auto_commit=False,
                    )
                except HoldStateError:
                    hold_release = None

            withdrawal_request = await self.wallet_repository.update_withdrawal_request(
                request=withdrawal_request,
                status=WITHDRAWAL_STATUS_REJECTED,
                rejection_reason=(reason or "").strip(),
                resolved_at=now,
            )
            await self.audit_log_repository.create_log(
                actor_id=actor_uuid,
                action="wallet_withdrawal_rejected",
                target_entity="wallet_withdrawal_request",
                target_id=withdrawal_request.id,
                details={
                    "wallet_id": str(withdrawal_request.wallet_id),
                    "amount_usd": float(withdrawal_request.amount_usd),
                    "hold_id": str(withdrawal_request.hold_id)
                    if withdrawal_request.hold_id
                    else "",
                    "reason": (reason or "").strip(),
                },
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        log_event(
            logger,
            "wallet.withdrawal.rejected",
            actor_user_id=actor_user_id,
            withdrawal_id=str(withdrawal_request.id),
            amount_usd=float(withdrawal_request.amount_usd),
            status=withdrawal_request.status,
            reason=(reason or "").strip(),
            hold_released=bool(hold_release),
        )

        return {
            "withdrawal": self._serialize_withdrawal_request(withdrawal_request),
            "hold_release": hold_release,
            "idempotent_replay": False,
        }

    async def list_withdrawal_requests(
        self,
        *,
        user_id: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        user_uuid = self._parse_uuid(user_id)
        requests = await self.wallet_repository.list_withdrawal_requests_for_user(
            user_id=user_uuid,
            limit=limit,
        )
        return [self._serialize_withdrawal_request(item, mask_pii=True) for item in requests]

    async def credit_wallet(
        self,
        *,
        user_id: str,
        amount_usd: float | Decimal,
        entry_type: str,
        description: str,
        reference: str | None,
        wallet_type: str = "principal",
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        amount = self._money(amount_usd)
        if amount <= 0:
            raise InvalidAmountError("Monto inválido")

        user_uuid = self._parse_uuid(user_id)
        try:
            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
                for_update=True,
            )
            if not wallet:
                wallet = await self.wallet_repository.create_wallet(
                    user_id=user_uuid,
                    wallet_type=wallet_type,
                    currency_code="USD",
                    initial_balance=Decimal("0.00"),
                )

            wallet = await self.wallet_repository.update_wallet_balance(
                wallet=wallet,
                new_balance=self._money(wallet.balance + amount),
            )
            ledger_entry = await self.wallet_repository.append_ledger_entry(
                wallet_id=wallet.id,
                entry_type=entry_type,
                amount=amount,
                reference_id=reference,
                description=description,
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise

        return {
            "wallet": self._serialize_wallet(wallet),
            "ledger_entry": self._serialize_ledger_entry(ledger_entry, str(wallet.user_id)),
        }

    async def withdraw_funds(
        self,
        *,
        user_id: str,
        amount_usd: float | Decimal,
        description: str,
        reference: str | None = None,
        actor_user_id: str | None = None,
        is_admin_action: bool = False,
        is_exceptional: bool = False,
        wallet_type: str = "principal",
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        amount = self._money(amount_usd)
        if amount <= 0:
            raise InvalidAmountError("Monto de retiro inválido")

        user_uuid = self._parse_uuid(user_id)
        try:
            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
                for_update=True,
            )
            if not wallet:
                raise WalletNotFoundError("Wallet no encontrada")

            held_total = await self.wallet_repository.get_active_holds_total(wallet_id=wallet.id)
            available = self._money(wallet.balance - held_total)
            if available < amount:
                raise InsufficientFundsError(available=available)

            wallet = await self.wallet_repository.update_wallet_balance(
                wallet=wallet,
                new_balance=self._money(wallet.balance - amount),
            )
            ledger_entry = await self.wallet_repository.append_ledger_entry(
                wallet_id=wallet.id,
                entry_type="WITHDRAW",
                amount=-amount,
                reference_id=reference,
                description=description,
            )
            is_exceptional_tx = is_exceptional or amount >= EXCEPTIONAL_WITHDRAW_THRESHOLD
            if is_admin_action or is_exceptional_tx:
                audit_actor_uuid = self._parse_uuid(actor_user_id or user_id)
                audit_action = (
                    "wallet_admin_withdraw"
                    if is_admin_action
                    else "wallet_exceptional_withdraw"
                )
                await self.audit_log_repository.create_log(
                    actor_id=audit_actor_uuid,
                    action=audit_action,
                    target_entity="wallet_ledger",
                    target_id=ledger_entry.id,
                    details={
                        "wallet_id": str(wallet.id),
                        "beneficiary_user_id": user_id,
                        "amount_usd": float(amount),
                        "reference": reference or "",
                        "description": description,
                    },
                )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise

        return {
            "wallet": self._serialize_wallet(wallet),
            "ledger_entry": self._serialize_ledger_entry(ledger_entry, str(wallet.user_id)),
        }

    async def process_payment_hold(
        self,
        *,
        user_id: str,
        amount_usd: float | Decimal,
        reason: str,
        reference_id: str,
        wallet_type: str = "principal",
        origin_service: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        amount = self._money(amount_usd)
        if amount <= 0:
            raise InvalidAmountError("Monto de hold inválido")

        user_uuid = self._parse_uuid(user_id)
        try:
            # W-A4: advisory lock global por usuario antes de cualquier
            # path que pueda crear la wallet. Sin esto, dos requests P2P
            # simultáneos sobre un usuario sin wallet generaban dos filas
            # y dejaban holds huérfanos.
            await self._acquire_user_wallet_lock(user_uuid)
            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
                for_update=True,
            )
            if not wallet:
                wallet = await self.wallet_repository.create_wallet(
                    user_id=user_uuid,
                    wallet_type=wallet_type,
                    currency_code="USD",
                    initial_balance=Decimal("0.00"),
                )

            held_total = await self.wallet_repository.get_active_holds_total(wallet_id=wallet.id)
            available = self._money(wallet.balance - held_total)
            if available < amount:
                raise InsufficientFundsError(available=available)

            hold = await self.wallet_repository.create_hold(
                wallet_id=wallet.id,
                amount=amount,
                reason=f"{reason} | ref:{reference_id}",
                origin_service=origin_service,
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise

        return {
            "hold": self._serialize_hold(hold, str(wallet.user_id)),
            "available_after_hold": float(self._money(available - amount)),
            "held_total_after": float(self._money(held_total + amount)),
        }

    async def get_active_hold_by_reference(
        self,
        *,
        user_id: str,
        reference_id: str,
        wallet_type: str = "principal",
        for_update: bool = False,
    ) -> dict[str, Any] | None:
        user_uuid = self._parse_uuid(user_id)
        wallet = await self.wallet_repository.get_wallet_by_user_id(
            user_id=user_uuid,
            wallet_type=wallet_type,
            for_update=for_update,
        )
        if not wallet:
            return None

        hold = await self.wallet_repository.get_active_hold_by_reference(
            wallet_id=wallet.id,
            reference_id=reference_id,
            for_update=for_update,
        )
        if not hold:
            return None
        return self._serialize_hold(hold, user_id)

    async def capture_hold_by_reference(
        self,
        *,
        user_id: str,
        reference_id: str,
        amount_usd: float | Decimal | None = None,
        wallet_type: str = "principal",
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        wallet = await self.wallet_repository.get_wallet_by_user_id(
            user_id=user_uuid,
            wallet_type=wallet_type,
            for_update=True,
        )
        if not wallet:
            raise WalletNotFoundError("Wallet no encontrada")

        hold = await self.wallet_repository.get_active_hold_by_reference(
            wallet_id=wallet.id,
            reference_id=reference_id,
            for_update=True,
        )
        if not hold:
            raise HoldNotFoundError("Hold no encontrado para la referencia del servicio")

        return await self.charge_hold(
            hold_id=str(hold.id),
            amount_usd=amount_usd,
            auto_commit=auto_commit,
        )

    async def list_transactions(
        self,
        *,
        user_id: str,
        wallet_type: str = "principal",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        user_uuid = self._parse_uuid(user_id)
        wallet = await self.wallet_repository.get_wallet_by_user_id(
            user_id=user_uuid,
            wallet_type=wallet_type,
        )
        if not wallet:
            return []
        entries = await self.wallet_repository.list_ledger_entries(wallet_id=wallet.id, limit=limit)
        return [self._serialize_ledger_entry(entry, user_id) for entry in entries]

    async def list_holds(
        self,
        *,
        user_id: str,
        wallet_type: str = "principal",
        active_only: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        user_uuid = self._parse_uuid(user_id)
        wallet = await self.wallet_repository.get_wallet_by_user_id(
            user_id=user_uuid,
            wallet_type=wallet_type,
        )
        if not wallet:
            return []
        holds = await self.wallet_repository.list_holds(
            wallet_id=wallet.id,
            active_only=active_only,
            limit=limit,
        )
        return [self._serialize_hold(hold, user_id) for hold in holds]

    async def release_hold(
        self,
        *,
        user_id: str,
        hold_id: str,
        wallet_type: str = "principal",
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        hold_uuid = self._parse_uuid(hold_id)
        try:
            wallet = await self.wallet_repository.get_wallet_by_user_id(
                user_id=user_uuid,
                wallet_type=wallet_type,
                for_update=True,
            )
            if not wallet:
                raise WalletNotFoundError("Wallet no encontrada")

            hold = await self.wallet_repository.get_hold_by_id(
                hold_id=hold_uuid,
                for_update=True,
            )
            if not hold or hold.wallet_id != wallet.id:
                raise HoldNotFoundError("Hold no encontrado")
            if hold.status != "activo":
                raise HoldStateError("Este hold ya fue procesado")
            if hold.origin_service and hold.origin_service != "user_manual":
                raise HTTPException(
                    status_code=403,
                    detail="No puede liberar un hold creado por un servicio externo",
                )

            hold = await self.wallet_repository.update_hold_status(
                hold=hold,
                status="liberado",
                resolved_at=datetime.now(timezone.utc),
            )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise
        return self._serialize_hold(hold, user_id)

    async def charge_hold(
        self,
        *,
        hold_id: str,
        amount_usd: float | Decimal | None = None,
        actor_user_id: str | None = None,
        is_admin_action: bool = False,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        hold_uuid = self._parse_uuid(hold_id)
        try:
            hold = await self.wallet_repository.get_hold_by_id(
                hold_id=hold_uuid,
                for_update=True,
            )
            if not hold:
                raise HoldNotFoundError("Hold no encontrado")
            if hold.status != "activo":
                raise HoldStateError("Este hold ya fue procesado")

            wallet = await self.wallet_repository.get_wallet_by_id(
                wallet_id=hold.wallet_id,
                for_update=True,
            )
            if not wallet:
                raise WalletNotFoundError("Wallet no encontrada")

            hold_amount = self._money(hold.amount)
            charge_amount = hold_amount if amount_usd is None else self._money(amount_usd)
            if charge_amount <= 0:
                raise InvalidAmountError("Monto de cobro inválido")
            if charge_amount > hold_amount:
                charge_amount = hold_amount
            if wallet.balance < charge_amount:
                raise InsufficientFundsError(available=self._money(wallet.balance))

            wallet = await self.wallet_repository.update_wallet_balance(
                wallet=wallet,
                new_balance=self._money(wallet.balance - charge_amount),
            )
            hold = await self.wallet_repository.update_hold_status(
                hold=hold,
                status="capturado",
                resolved_at=datetime.now(timezone.utc),
            )
            ledger_entry = await self.wallet_repository.append_ledger_entry(
                wallet_id=wallet.id,
                entry_type="HOLD_CHARGE",
                amount=-charge_amount,
                reference_id=str(hold.id),
                description=f"Cobro de hold: {hold.reason or ''}".strip(),
            )
            if is_admin_action:
                audit_actor_uuid = self._parse_uuid(actor_user_id or str(wallet.user_id))
                await self.audit_log_repository.create_log(
                    actor_id=audit_actor_uuid,
                    action="wallet_admin_hold_charge",
                    target_entity="hold",
                    target_id=hold.id,
                    details={
                        "hold_id": str(hold.id),
                        "wallet_id": str(wallet.id),
                        "beneficiary_user_id": str(wallet.user_id),
                        "charged_amount": float(charge_amount),
                        "reason": hold.reason or "",
                    },
                )
            if auto_commit:
                await self.session.commit()
        except Exception:
            if auto_commit:
                await self.session.rollback()
            raise

        return {
            "hold": self._serialize_hold(hold, str(wallet.user_id)),
            "wallet": self._serialize_wallet(wallet),
            "ledger_entry": self._serialize_ledger_entry(ledger_entry, str(wallet.user_id)),
            "charged_amount": float(charge_amount),
        }

    @staticmethod
    def _parse_uuid(value: str) -> uuid.UUID:
        try:
            return uuid.UUID(str(value))
        except (ValueError, TypeError) as exc:
            raise WalletServiceError("Identificador inválido") from exc

    @staticmethod
    def _money(value: float | Decimal) -> Decimal:
        return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def _money_str(value: float | Decimal | None) -> str | None:
        """W-A7: representación canónica de dinero como string decimal.

        El frontend que parse este campo con ``Decimal`` / ``BigNumber.js``
        evita las pérdidas de precisión IEEE-754 inherentes a ``float``.
        """
        if value is None:
            return None
        return f"{Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)}"

    async def _notify_admins_exceptional_withdrawal(
        self,
        *,
        withdrawal_id: str,
        user_id: str,
        amount_usd: Decimal,
    ) -> None:
        """W-A9: avisa a los administradores activos cuando un retiro alcanza
        el umbral excepcional. Errores en la notificación no abortan el flujo
        de retiro — el evento estructurado en logs queda como fallback.
        """
        log_event(
            logger,
            "wallet.withdrawal.exceptional_alert",
            user_id=user_id,
            withdrawal_id=withdrawal_id,
            amount_usd=float(amount_usd),
            threshold_usd=float(EXCEPTIONAL_WITHDRAW_THRESHOLD),
        )
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415
            from infrastructure.models.identity import Role, User as _User, UserRole  # noqa: PLC0415
            from sqlalchemy import select as _select  # noqa: PLC0415

            stmt = (
                _select(_User.id)
                .join(UserRole, _User.id == UserRole.user_id)
                .join(Role, UserRole.role_id == Role.id)
                .where(Role.name.in_(["admin", "admin_ops"]))
                .where(_User.is_active.is_(True))
            )
            result = await self.session.execute(stmt)
            admin_ids = [str(row[0]) for row in result.all()]
            if not admin_ids:
                return
            notificator = NotificatorService(session=self.session)
            await notificator.notify_multi(
                user_ids=admin_ids,
                notification_type="wallet_exceptional_withdrawal",
                title="Retiro excepcional pendiente",
                body=(
                    f"Solicitud de retiro por ${amount_usd} USD del usuario "
                    f"{user_id[:8]} requiere revisión manual."
                ),
                data={
                    "withdrawal_id": withdrawal_id,
                    "user_id": user_id,
                    "amount_usd": str(amount_usd),
                    "type": "exceptional_withdrawal",
                },
            )
        except Exception:
            # Notificación best-effort — el log estructurado anterior ya
            # garantiza trazabilidad para SOC/SIEM.
            pass

    async def _acquire_user_wallet_lock(self, user_uuid: uuid.UUID) -> None:
        """W-A4: advisory lock por usuario para evitar que dos transacciones
        creen wallets duplicadas (UNIQUE las salvaría a costa de errores
        500). Se libera al finalizar la transacción.
        """
        # int64 firmado a partir de los primeros 8 bytes del UUID — colisión
        # despreciable y compatible con la firma int de pg_advisory_xact_lock.
        lock_key = int.from_bytes(user_uuid.bytes[:8], "big", signed=True)
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(:k)"),
            {"k": lock_key},
        )

    @staticmethod
    def _serialize_wallet(wallet: Wallet) -> dict[str, Any]:
        return {
            "wallet_id": str(wallet.id),
            "user_id": str(wallet.user_id),
            "wallet_type": wallet.wallet_type,
            "currency_code": wallet.currency_code,
            # W-A7: legacy float (deprecated) + canonical decimal-as-string.
            "balance": float(wallet.balance),
            "balance_decimal": WalletService._money_str(wallet.balance),
            "is_active": wallet.is_active,
            "created_at": wallet.created_at.isoformat() if wallet.created_at else None,
            "updated_at": wallet.updated_at.isoformat() if wallet.updated_at else None,
        }

    @staticmethod
    def _serialize_ledger_entry(entry: WalletLedger, user_id: str) -> dict[str, Any]:
        return {
            "transaction_id": str(entry.id),
            "user_id": user_id,
            "amount_usd": float(entry.amount),
            "amount_usd_decimal": WalletService._money_str(entry.amount),
            "type": entry.entry_type.lower(),
            "status": "completed",
            "reference": entry.reference_id,
            "description": entry.description or "",
            "created_at": entry.created_at.isoformat() if entry.created_at else None,
        }

    @staticmethod
    def _serialize_hold(hold: Hold, user_id: str) -> dict[str, Any]:
        reason = hold.reason or ""
        plain_reason = reason
        reference_id = None
        if " | ref:" in reason:
            plain_reason, reference_id = reason.split(" | ref:", maxsplit=1)
        return {
            "hold_id": str(hold.id),
            "user_id": user_id,
            "amount_usd": float(hold.amount),
            "amount_usd_decimal": WalletService._money_str(hold.amount),
            "reason": plain_reason,
            "reference_id": reference_id,
            "origin_service": hold.origin_service,
            "status": STATUS_DB_TO_API.get(hold.status, hold.status),
            "created_at": hold.created_at.isoformat() if hold.created_at else None,
            "resolved_at": hold.resolved_at.isoformat() if hold.resolved_at else None,
        }

    @staticmethod
    def _serialize_recharge_request(
        request: WalletRechargeRequest,
        *,
        mask_pii: bool = False,
    ) -> dict[str, Any]:
        phone = mask_phone(request.phone) if mask_pii else request.phone
        payment_reference = (
            mask_account(request.payment_reference) if mask_pii else request.payment_reference
        )
        return {
            "recharge_id": str(request.id),
            "wallet_id": str(request.wallet_id),
            "user_id": str(request.user_id),
            "status": request.status,
            "amount_bs": float(request.amount_bs),
            "amount_bs_decimal": WalletService._money_str(request.amount_bs),
            "amount_usd": float(request.amount_usd),
            "amount_usd_decimal": WalletService._money_str(request.amount_usd),
            "payment_method": request.payment_method,
            "payment_reference": payment_reference,
            "bank_name": request.bank_name,
            "phone": phone,
            "provider_reference": request.provider_reference,
            "ledger_entry_id": str(request.ledger_entry_id)
            if request.ledger_entry_id
            else None,
            "verified_by_user_id": str(request.verified_by_user_id)
            if request.verified_by_user_id
            else None,
            "rejection_reason": request.rejection_reason or "",
            "resolved_at": request.resolved_at.isoformat() if request.resolved_at else None,
            "created_at": request.created_at.isoformat() if request.created_at else None,
            "updated_at": request.updated_at.isoformat() if request.updated_at else None,
        }

    @staticmethod
    def _serialize_withdrawal_request(
        request: WalletWithdrawalRequest,
        *,
        mask_pii: bool = False,
    ) -> dict[str, Any]:
        phone = mask_phone(request.phone) if mask_pii else request.phone
        document_id = mask_document_id(request.document_id) if mask_pii else request.document_id
        return {
            "withdrawal_id": str(request.id),
            "wallet_id": str(request.wallet_id),
            "user_id": str(request.user_id),
            "status": request.status,
            "amount_usd": float(request.amount_usd),
            "amount_usd_decimal": WalletService._money_str(request.amount_usd),
            "bank_name": request.bank_name,
            "phone": phone,
            "document_id": document_id,
            "description": request.description or "",
            "hold_id": str(request.hold_id) if request.hold_id else None,
            "ledger_entry_id": str(request.ledger_entry_id)
            if request.ledger_entry_id
            else None,
            "external_reference": request.external_reference,
            "approved_by_user_id": str(request.approved_by_user_id)
            if request.approved_by_user_id
            else None,
            "settled_by_user_id": str(request.settled_by_user_id)
            if request.settled_by_user_id
            else None,
            "rejection_reason": request.rejection_reason or "",
            "approved_at": request.approved_at.isoformat() if request.approved_at else None,
            "settled_at": request.settled_at.isoformat() if request.settled_at else None,
            "resolved_at": request.resolved_at.isoformat() if request.resolved_at else None,
            "created_at": request.created_at.isoformat() if request.created_at else None,
            "updated_at": request.updated_at.isoformat() if request.updated_at else None,
        }
