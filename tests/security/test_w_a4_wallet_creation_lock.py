"""W-A4 regression: ``WalletService`` exposes an advisory-lock helper that
must run before any wallet auto-creation path. We assert the helper exists
and that ``initialize_wallet`` and ``process_payment_hold`` invoke it.
"""
from __future__ import annotations

import inspect

from application.services.wallet_service import WalletService


def test_acquire_user_wallet_lock_exists():
    assert hasattr(WalletService, "_acquire_user_wallet_lock")
    src = inspect.getsource(WalletService._acquire_user_wallet_lock)
    assert "pg_advisory_xact_lock" in src, (
        "Wallet creation lock must use Postgres advisory lock"
    )


def test_initialize_wallet_acquires_lock():
    src = inspect.getsource(WalletService.initialize_wallet)
    assert "_acquire_user_wallet_lock" in src, (
        "initialize_wallet must acquire the per-user advisory lock"
    )


def test_process_payment_hold_acquires_lock():
    src = inspect.getsource(WalletService.process_payment_hold)
    assert "_acquire_user_wallet_lock" in src, (
        "process_payment_hold must acquire the per-user advisory lock "
        "before checking/creating the wallet (W-A4)"
    )
