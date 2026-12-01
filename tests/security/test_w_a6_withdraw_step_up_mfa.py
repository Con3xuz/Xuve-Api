"""W-A6 regression: withdrawals at or above $100 USD must require a fresh
TOTP code in ``X-MFA-Token``. Smaller withdrawals stay frictionless. The
validator delegates verification to ``AuthService.verify_admin_mfa`` which
reuses the existing TOTP plumbing.
"""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import routes.wallet_routes as wallet_routes


class _DummyRequest:
    def __init__(self, headers: dict | None = None):
        self.headers = headers or {}


def _build_session_mock(today_total: Decimal = Decimal("0.00")) -> AsyncMock:
    result = MagicMock()
    result.scalar_one.return_value = today_total
    result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.mark.asyncio
async def test_threshold_exists_and_is_low_friction():
    assert wallet_routes.WITHDRAW_STEP_UP_USD_THRESHOLD == Decimal("100.00")


@pytest.mark.asyncio
async def test_step_up_required_when_amount_at_threshold(monkeypatch):
    monkeypatch.setattr(
        wallet_routes,
        "AuthService",
        lambda **_: AsyncMock(verify_admin_mfa=AsyncMock(return_value=True)),
    )
    request = _DummyRequest(headers={})  # missing X-MFA-Token
    with pytest.raises(HTTPException) as exc_info:
        await wallet_routes._enforce_step_up_mfa_for_amount(
            request=request,
            session=_build_session_mock(),
            user={"user_id": "00000000-0000-0000-0000-000000000001"},
            amount_usd=Decimal("100.00"),
        )
    assert exc_info.value.status_code == 428


@pytest.mark.asyncio
async def test_step_up_skipped_below_threshold():
    request = _DummyRequest(headers={})
    # Should not raise, regardless of headers
    await wallet_routes._enforce_step_up_mfa_for_amount(
        request=request,
        session=_build_session_mock(),
        user={"user_id": "00000000-0000-0000-0000-000000000001"},
        amount_usd=Decimal("99.99"),
    )


@pytest.mark.asyncio
async def test_step_up_rejects_invalid_otp(monkeypatch):
    monkeypatch.setattr(
        wallet_routes,
        "AuthService",
        lambda **_: AsyncMock(verify_admin_mfa=AsyncMock(return_value=False)),
    )
    request = _DummyRequest(headers={"X-MFA-Token": "000000"})
    with pytest.raises(HTTPException) as exc_info:
        await wallet_routes._enforce_step_up_mfa_for_amount(
            request=request,
            session=_build_session_mock(),
            user={"user_id": "00000000-0000-0000-0000-000000000001"},
            amount_usd=Decimal("250.00"),
        )
    assert exc_info.value.status_code == 403
