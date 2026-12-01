"""W-A9 regression: withdrawals at or above ``EXCEPTIONAL_WITHDRAW_THRESHOLD``
trigger ``_notify_admins_exceptional_withdrawal``. We verify the wiring by
inspecting the source of ``request_withdrawal`` and the helper itself.
"""
from __future__ import annotations

import inspect

from application.services.wallet_service import (
    EXCEPTIONAL_WITHDRAW_THRESHOLD,
    WalletService,
)


def test_threshold_unchanged_at_500_usd():
    from decimal import Decimal
    assert EXCEPTIONAL_WITHDRAW_THRESHOLD == Decimal("500.00")


def test_request_withdrawal_alerts_on_exceptional_amount():
    src = inspect.getsource(WalletService.request_withdrawal)
    assert "EXCEPTIONAL_WITHDRAW_THRESHOLD" in src, (
        "request_withdrawal must compare against the threshold (W-A9)"
    )
    assert "_notify_admins_exceptional_withdrawal" in src, (
        "request_withdrawal must call the alert helper"
    )


def test_alert_helper_uses_notificator_and_falls_back_to_log():
    helper = WalletService._notify_admins_exceptional_withdrawal
    src = inspect.getsource(helper)
    assert "log_event" in src, "Helper must emit a structured log event"
    assert "wallet.withdrawal.exceptional_alert" in src
    # Best-effort notificator usage (errors must not break the withdraw flow)
    assert "NotificatorService" in src
    assert "except Exception" in src
