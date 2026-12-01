"""W-A2 regression: the Pago Móvil webhook must reject payloads where the
``phone`` or ``amount_bs`` do not match the original recharge request, even
if the HMAC signature is valid. Reference must be normalized so that
``"abc 123"`` and ``"ABC123"`` map to the same canonical form.
"""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from application.services.payment_webhook_service import (
    PaymentWebhookService,
    _normalize_phone,
    _normalize_reference,
)


def _make_recharge(
    *,
    phone: str | None,
    amount_bs: Decimal | None,
    status: str = "pending_verification",
    payment_reference: str = "ABC123",
):
    obj = MagicMock()
    obj.id = "00000000-0000-0000-0000-000000000001"
    obj.user_id = "00000000-0000-0000-0000-000000000abc"
    obj.phone = phone
    obj.amount_bs = amount_bs
    obj.status = status
    obj.payment_reference = payment_reference
    return obj


def _make_session_returning(recharge):
    session = MagicMock()
    scalar_proxy = MagicMock()
    scalar_proxy.scalar_one_or_none.return_value = recharge
    session.execute = AsyncMock(return_value=scalar_proxy)
    session.rollback = AsyncMock()
    return session


def test_normalize_reference_strips_punctuation_and_case():
    assert _normalize_reference("abc 123") == "ABC123"
    assert _normalize_reference("  ABC-123 ") == "ABC123"
    assert _normalize_reference("ABC123") == "ABC123"


def test_normalize_phone_keeps_last_10_digits():
    assert _normalize_phone("+58 412 1234567") == "4121234567"
    assert _normalize_phone("04121234567") == "4121234567"
    assert _normalize_phone(None) == ""


@pytest.mark.asyncio
async def test_webhook_rejects_phone_mismatch():
    recharge = _make_recharge(phone="04121111111", amount_bs=Decimal("100.00"))
    session = _make_session_returning(recharge)
    service = PaymentWebhookService.__new__(PaymentWebhookService)
    service._session = session
    service._notificator = AsyncMock()
    service._wallet_service = AsyncMock()

    result = await service.process_pago_movil(
        reference="ABC123",
        phone="04129999999",  # ← attacker-controlled phone
        amount_bs="100.00",
    )

    assert result == {"matched": False, "reason": "phone_mismatch"}
    service._wallet_service.approve_recharge.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_rejects_amount_mismatch():
    recharge = _make_recharge(phone="04121111111", amount_bs=Decimal("100.00"))
    session = _make_session_returning(recharge)
    service = PaymentWebhookService.__new__(PaymentWebhookService)
    service._session = session
    service._notificator = AsyncMock()
    service._wallet_service = AsyncMock()

    result = await service.process_pago_movil(
        reference="ABC123",
        phone="04121111111",
        amount_bs="999.99",  # ← inflated amount
    )

    assert result == {"matched": False, "reason": "amount_mismatch"}
    service._wallet_service.approve_recharge.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_accepts_matching_payload():
    recharge = _make_recharge(phone="+58 412 1111111", amount_bs=Decimal("100.00"))
    session = _make_session_returning(recharge)
    service = PaymentWebhookService.__new__(PaymentWebhookService)
    service._session = session
    service._notificator = AsyncMock()
    service._wallet_service = AsyncMock()
    service._wallet_service.approve_recharge = AsyncMock(return_value={"ok": True})

    result = await service.process_pago_movil(
        reference="abc 123",  # different formatting, same canonical reference
        phone="04121111111",
        amount_bs="100.00",
    )

    assert result["matched"] is True
    service._wallet_service.approve_recharge.assert_awaited_once()
