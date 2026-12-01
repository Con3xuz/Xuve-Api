from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from application.services.wallet_service import (
    IdempotencyConflictError,
    InsufficientFundsError,
    WalletService,
)

pytestmark = pytest.mark.asyncio


def _build_wallet(*, wallet_id: uuid.UUID, user_id: uuid.UUID, balance: Decimal) -> SimpleNamespace:
    return SimpleNamespace(
        id=wallet_id,
        user_id=user_id,
        wallet_type="principal",
        currency_code="USD",
        balance=balance,
        is_active=True,
        created_at=None,
        updated_at=None,
    )


def _build_hold(*, hold_id: uuid.UUID, wallet_id: uuid.UUID, amount: Decimal) -> SimpleNamespace:
    return SimpleNamespace(
        id=hold_id,
        wallet_id=wallet_id,
        status="activo",
        amount=amount,
        reason="test_hold",
        origin_service=None,
        created_at=None,
        resolved_at=None,
    )


def _build_recharge_request(
    *,
    request_id: uuid.UUID,
    wallet_id: uuid.UUID,
    user_id: uuid.UUID,
    status: str,
    amount_bs: Decimal = Decimal("500.00"),
    amount_usd: Decimal = Decimal("10.00"),
    payment_method: str = "pago_movil",
    payment_reference: str = "ref_123",
    bank_name: str | None = None,
    phone: str | None = None,
    document_id: str | None = None,
    idempotency_key: str = "idem-recharge-1",
    ledger_entry_id: uuid.UUID | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=request_id,
        wallet_id=wallet_id,
        user_id=user_id,
        status=status,
        amount_bs=amount_bs,
        amount_usd=amount_usd,
        payment_method=payment_method,
        payment_reference=payment_reference,
        bank_name=bank_name,
        phone=phone,
        document_id=document_id,
        idempotency_key=idempotency_key,
        provider_reference=None,
        ledger_entry_id=ledger_entry_id,
        verified_by_user_id=None,
        rejection_reason=None,
        resolved_at=None,
        created_at=None,
        updated_at=None,
    )


def _build_withdrawal_request(
    *,
    request_id: uuid.UUID,
    wallet_id: uuid.UUID,
    user_id: uuid.UUID,
    status: str,
    amount_usd: Decimal = Decimal("20.00"),
    idempotency_key: str = "idem-withdraw-1",
    hold_id: uuid.UUID | None = None,
    ledger_entry_id: uuid.UUID | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=request_id,
        wallet_id=wallet_id,
        user_id=user_id,
        status=status,
        amount_usd=amount_usd,
        bank_name="Banco Test",
        phone="04141234567",
        document_id="12345678",
        description="Retiro a Pago Móvil - Banco Test",
        idempotency_key=idempotency_key,
        hold_id=hold_id,
        ledger_entry_id=ledger_entry_id,
        external_reference=None,
        approved_by_user_id=None,
        settled_by_user_id=None,
        rejection_reason=None,
        approved_at=None,
        settled_at=None,
        resolved_at=None,
        created_at=None,
        updated_at=None,
    )


async def test_withdraw_funds_rejects_when_held_funds_reduce_available_balance(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_wallet_by_user_id.return_value = _build_wallet(
        wallet_id=wallet_id,
        user_id=user_id,
        balance=Decimal("100.00"),
    )
    wallet_repository.get_active_holds_total.return_value = Decimal("90.00")

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    with pytest.raises(InsufficientFundsError) as exc_info:
        await service.withdraw_funds(
            user_id=str(user_id),
            amount_usd=Decimal("50.00"),
            description="Retiro a Pago Móvil - Banco de Venezuela",
        )

    assert exc_info.value.available == Decimal("10.00")
    wallet_repository.update_wallet_balance.assert_not_called()
    wallet_repository.append_ledger_entry.assert_not_called()
    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_awaited_once()


async def test_process_payment_hold_rejects_when_available_balance_is_insufficient(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_wallet_by_user_id.return_value = _build_wallet(
        wallet_id=wallet_id,
        user_id=user_id,
        balance=Decimal("10.00"),
    )
    wallet_repository.get_active_holds_total.return_value = Decimal("9.50")

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    with pytest.raises(InsufficientFundsError) as exc_info:
        await service.process_payment_hold(
            user_id=str(user_id),
            amount_usd=2,
            reason="ride_fare_hold",
            reference_id="service_test_001",
        )

    assert exc_info.value.available == Decimal("0.50")
    wallet_repository.create_hold.assert_not_called()
    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_awaited_once()


async def test_charge_hold_rejects_when_wallet_balance_is_insufficient(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    hold_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_hold_by_id.return_value = _build_hold(
        hold_id=hold_id,
        wallet_id=wallet_id,
        amount=Decimal("20.00"),
    )
    wallet_repository.get_wallet_by_id.return_value = _build_wallet(
        wallet_id=wallet_id,
        user_id=user_id,
        balance=Decimal("5.00"),
    )

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    with pytest.raises(InsufficientFundsError) as exc_info:
        await service.charge_hold(
            hold_id=str(hold_id),
            amount_usd=10,
        )

    assert exc_info.value.available == Decimal("5.00")
    wallet_repository.update_wallet_balance.assert_not_called()
    wallet_repository.append_ledger_entry.assert_not_called()
    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_awaited_once()


async def test_request_recharge_creates_pending_operation_without_crediting_balance(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    recharge_request_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_recharge_request_by_user_idempotency_key.return_value = None
    wallet_repository.get_wallet_by_user_id.return_value = _build_wallet(
        wallet_id=wallet_id,
        user_id=user_id,
        balance=Decimal("100.00"),
    )
    wallet_repository.create_recharge_request.return_value = _build_recharge_request(
        request_id=recharge_request_id,
        wallet_id=wallet_id,
        user_id=user_id,
        status="pending_verification",
    )

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    result = await service.request_recharge(
        user_id=str(user_id),
        amount_bs=500,
        exchange_rate=50,
        payment_method="pago_movil",
        payment_reference="ref_123",
        idempotency_key="idem-recharge-1",
    )

    assert result["recharge"]["status"] == "pending_verification"
    assert result["credited"] is False
    wallet_repository.update_wallet_balance.assert_not_called()
    wallet_repository.append_ledger_entry.assert_not_called()
    async_session_mock.commit.assert_awaited_once()


async def test_request_recharge_returns_idempotent_replay_without_second_creation(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    recharge_request_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_recharge_request_by_user_idempotency_key.return_value = (
        _build_recharge_request(
            request_id=recharge_request_id,
            wallet_id=wallet_id,
            user_id=user_id,
            status="pending_verification",
        )
    )

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    result = await service.request_recharge(
        user_id=str(user_id),
        amount_bs=500,
        exchange_rate=50,
        payment_method="pago_movil",
        payment_reference="ref_123",
        idempotency_key="idem-recharge-1",
    )

    assert result["idempotent_replay"] is True
    wallet_repository.create_recharge_request.assert_not_called()
    wallet_repository.update_wallet_balance.assert_not_called()
    wallet_repository.append_ledger_entry.assert_not_called()


async def test_request_recharge_rejects_idempotency_key_payload_conflict(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    recharge_request_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_recharge_request_by_user_idempotency_key.return_value = (
        _build_recharge_request(
            request_id=recharge_request_id,
            wallet_id=wallet_id,
            user_id=user_id,
            status="pending_verification",
            amount_bs=Decimal("700.00"),
        )
    )

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    with pytest.raises(IdempotencyConflictError):
        await service.request_recharge(
            user_id=str(user_id),
            amount_bs=500,
            exchange_rate=50,
            payment_method="pago_movil",
            payment_reference="ref_123",
            idempotency_key="idem-recharge-1",
        )

    wallet_repository.create_recharge_request.assert_not_called()
    wallet_repository.update_wallet_balance.assert_not_called()
    wallet_repository.append_ledger_entry.assert_not_called()
    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_awaited_once()


async def test_request_withdrawal_creates_hold_without_immediate_debit(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    withdrawal_request_id = uuid.uuid4()
    hold_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_withdrawal_request_by_user_idempotency_key.return_value = None
    wallet_repository.get_wallet_by_user_id.return_value = _build_wallet(
        wallet_id=wallet_id,
        user_id=user_id,
        balance=Decimal("100.00"),
    )
    wallet_repository.get_active_holds_total.return_value = Decimal("10.00")
    wallet_repository.create_withdrawal_request.return_value = _build_withdrawal_request(
        request_id=withdrawal_request_id,
        wallet_id=wallet_id,
        user_id=user_id,
        status="pending_approval",
        hold_id=None,
    )
    wallet_repository.create_hold.return_value = _build_hold(
        hold_id=hold_id,
        wallet_id=wallet_id,
        amount=Decimal("25.00"),
    )
    wallet_repository.update_withdrawal_request.return_value = _build_withdrawal_request(
        request_id=withdrawal_request_id,
        wallet_id=wallet_id,
        user_id=user_id,
        status="pending_approval",
        hold_id=hold_id,
    )

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    result = await service.request_withdrawal(
        user_id=str(user_id),
        amount_usd=25,
        bank_name="Banco Test",
        phone="04141234567",
        document_id="12345678",
        description="Retiro a Pago Móvil - Banco Test",
        idempotency_key="idem-withdraw-1",
    )

    assert result["withdrawal"]["status"] == "pending_approval"
    assert result["withdrawal"]["hold_id"] == str(hold_id)
    wallet_repository.update_wallet_balance.assert_not_called()
    wallet_repository.append_ledger_entry.assert_not_called()
    wallet_repository.create_hold.assert_awaited_once()
    async_session_mock.commit.assert_awaited_once()


async def test_settle_withdrawal_charges_hold_and_marks_paid(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    actor_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    withdrawal_request_id = uuid.uuid4()
    hold_id = uuid.uuid4()
    ledger_entry_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_withdrawal_request_by_id.return_value = _build_withdrawal_request(
        request_id=withdrawal_request_id,
        wallet_id=wallet_id,
        user_id=user_id,
        status="approved",
        hold_id=hold_id,
    )
    wallet_repository.update_withdrawal_request.return_value = _build_withdrawal_request(
        request_id=withdrawal_request_id,
        wallet_id=wallet_id,
        user_id=user_id,
        status="paid",
        hold_id=hold_id,
        ledger_entry_id=ledger_entry_id,
    )

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )
    service.charge_hold = AsyncMock(
        return_value={
            "ledger_entry": {"transaction_id": str(ledger_entry_id)},
            "wallet": {"wallet_id": str(wallet_id)},
        }
    )

    result = await service.settle_withdrawal(
        withdrawal_request_id=str(withdrawal_request_id),
        actor_user_id=str(actor_id),
        external_reference="payout_001",
    )

    service.charge_hold.assert_awaited_once_with(
        hold_id=str(hold_id),
        amount_usd=Decimal("20.00"),
        actor_user_id=str(actor_id),
        is_admin_action=False,
        auto_commit=False,
    )
    assert result["withdrawal"]["status"] == "paid"
    assert result["ledger_entry"]["transaction_id"] == str(ledger_entry_id)
    async_session_mock.commit.assert_awaited_once()


async def test_request_withdrawal_returns_idempotent_replay_without_new_hold(
    async_session_mock: AsyncMock,
) -> None:
    user_id = uuid.uuid4()
    wallet_id = uuid.uuid4()
    withdrawal_request_id = uuid.uuid4()
    hold_id = uuid.uuid4()
    wallet_repository = AsyncMock()
    wallet_repository.get_withdrawal_request_by_user_idempotency_key.return_value = (
        _build_withdrawal_request(
            request_id=withdrawal_request_id,
            wallet_id=wallet_id,
            user_id=user_id,
            status="pending_approval",
            hold_id=hold_id,
        )
    )

    service = WalletService(
        session=async_session_mock,
        wallet_repository=wallet_repository,
        audit_log_repository=AsyncMock(),
    )

    result = await service.request_withdrawal(
        user_id=str(user_id),
        amount_usd=20,
        bank_name="Banco Test",
        phone="04141234567",
        document_id="12345678",
        description="Retiro a Pago Móvil - Banco Test",
        idempotency_key="idem-withdraw-1",
    )

    assert result["idempotent_replay"] is True
    wallet_repository.create_withdrawal_request.assert_not_called()
    wallet_repository.create_hold.assert_not_called()
    wallet_repository.update_wallet_balance.assert_not_called()
    wallet_repository.append_ledger_entry.assert_not_called()
