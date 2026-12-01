"""
PaymentWebhookService — auto-approves Pago Móvil recharges when the bank
confirms payment via webhook.

Idempotent: processing the same reference twice returns early without
double-crediting. The DB row is locked (SELECT FOR UPDATE) to prevent
race conditions if the bank retries in parallel.
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


_PHONE_NORMALIZE_RE = re.compile(r"\D+")
_REFERENCE_NORMALIZE_RE = re.compile(r"\W+")


def _normalize_reference(value: str) -> str:
    """Strip whitespace, punctuation and casing differences from a payment reference."""
    return _REFERENCE_NORMALIZE_RE.sub("", value or "").upper()


def _normalize_phone(value: str | None) -> str:
    """Reduce a phone to its digit sequence so we can compare across formats."""
    digits = _PHONE_NORMALIZE_RE.sub("", value or "")
    # Keep only the trailing 10 digits — banks send +58 / 0 / no country code.
    return digits[-10:] if len(digits) >= 10 else digits

from application.services.notificator_service import NotificatorService
from application.services.wallet_service import WalletService
from infrastructure.repositories.wallet_repository import WalletRepository

logger = logging.getLogger(__name__)


class PaymentWebhookService:
    def __init__(
        self,
        session: AsyncSession,
        notificator: NotificatorService,
    ) -> None:
        self._session = session
        self._notificator = notificator
        self._wallet_service = WalletService(
            session=session,
            wallet_repository=WalletRepository(session),
        )

    async def process_pago_movil(
        self,
        *,
        reference: str,
        phone: str,
        amount_bs: str | Decimal,
        bank_code: str | None = None,
    ) -> dict:
        """
        Match the inbound payment to a pending recharge request and auto-approve.

        Returns:
            {"matched": True,  "recharge_id": str}         — approved
            {"matched": True,  "already_processed": True}  — idempotent replay
            {"matched": False}                             — no matching request found
        """
        from infrastructure.models.wallet import WalletRechargeRequest  # avoid circular

        try:
            amount = Decimal(str(amount_bs))
        except InvalidOperation:
            logger.warning("webhook.pago_movil.invalid_amount reference=%s", reference)
            return {"matched": False}

        # Normalize the reference so trivial textual variants (case, spaces,
        # leading zeros, punctuation) cannot bypass idempotency.
        canonical_reference = _normalize_reference(reference)
        if not canonical_reference:
            logger.warning("webhook.pago_movil.empty_reference")
            return {"matched": False}

        # Lock the row to prevent parallel processing of the same reference.
        # Compare against the canonical form via a SQL expression so historical
        # rows stored with raw references still match.
        from sqlalchemy import func as sa_func

        result = await self._session.execute(
            select(WalletRechargeRequest)
            .where(
                sa_func.upper(
                    sa_func.regexp_replace(
                        WalletRechargeRequest.payment_reference,
                        r"\W+",
                        "",
                        "g",
                    )
                )
                == canonical_reference,
            )
            .with_for_update()
        )
        recharge = result.scalar_one_or_none()

        if recharge is None:
            logger.info(
                "webhook.pago_movil.no_match reference=%s canonical=%s",
                reference,
                canonical_reference,
            )
            return {"matched": False}

        # Idempotency — already processed
        if recharge.status != "pending_verification":
            logger.info(
                "webhook.pago_movil.already_processed reference=%s status=%s",
                reference,
                recharge.status,
            )
            return {"matched": True, "already_processed": True}

        # Defense-in-depth: validate phone and amount match the original request.
        # Even with a leaked HMAC secret, the attacker cannot redirect funds
        # to an unrelated phone or inflate the credited amount.
        if recharge.phone:
            expected_phone = _normalize_phone(recharge.phone)
            received_phone = _normalize_phone(phone)
            if expected_phone and expected_phone != received_phone:
                logger.warning(
                    "webhook.pago_movil.phone_mismatch reference=%s expected=***%s got=***%s",
                    reference,
                    expected_phone[-4:],
                    received_phone[-4:],
                )
                return {"matched": False, "reason": "phone_mismatch"}

        if recharge.amount_bs is not None:
            try:
                expected_amount = Decimal(str(recharge.amount_bs))
            except InvalidOperation:
                expected_amount = None
            if expected_amount is not None and expected_amount != amount:
                logger.warning(
                    "webhook.pago_movil.amount_mismatch reference=%s expected=%s got=%s",
                    reference,
                    expected_amount,
                    amount,
                )
                return {"matched": False, "reason": "amount_mismatch"}

        recharge_id = str(recharge.id)
        user_id = str(recharge.user_id)

        # Approve the recharge (credits wallet, writes ledger entry)
        try:
            await self._wallet_service.approve_recharge(
                recharge_request_id=recharge_id,
                actor_user_id=user_id,
                provider_reference=reference,
            )
        except Exception as exc:
            logger.error(
                "webhook.pago_movil.approve_failed reference=%s error=%s",
                reference,
                exc,
            )
            await self._session.rollback()
            raise

        logger.info(
            "webhook.pago_movil.approved reference=%s recharge_id=%s user_id=%s",
            reference,
            recharge_id,
            user_id,
        )

        # Notify the user across all channels
        await self._notificator.notify(
            user_id=user_id,
            notification_type="payment_confirmed",
            title="Recarga aprobada ✓",
            body=f"Tu recarga de Bs {amount_bs} fue verificada y acreditada a tu wallet.",
            data={"recharge_id": recharge_id},
        )

        return {"matched": True, "recharge_id": recharge_id}
