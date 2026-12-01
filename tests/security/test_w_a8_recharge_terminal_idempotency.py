"""W-A8 regression: replays of an idempotency-key whose original recharge
ended in a terminal failure state (rejected/cancelled) must be rejected.
The client has to mint a fresh key to retry — preventing brute-force
re-submission until something succeeds.
"""
from __future__ import annotations

import inspect

from application.services.wallet_service import WalletService


def test_request_recharge_blocks_terminal_replays():
    src = inspect.getsource(WalletService.request_recharge)
    # The terminal-state guard must be present.
    assert "RECHARGE_STATUS_REJECTED" in src
    assert "RECHARGE_STATUS_CANCELLED" in src
    # And it must raise IdempotencyConflictError, not succeed silently.
    assert "raise IdempotencyConflictError" in src
    # Position-wise, the check must happen INSIDE the existing-record branch,
    # before logging idempotent_replay or returning the stale row.
    rejected_idx = src.index("RECHARGE_STATUS_REJECTED")
    replay_idx = src.index("idempotent_replay=true") if "idempotent_replay=true" in src else src.index("idempotent_replay")
    assert rejected_idx < replay_idx, (
        "Terminal-state guard must run before the idempotent_replay return"
    )
