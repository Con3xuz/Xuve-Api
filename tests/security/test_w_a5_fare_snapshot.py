"""W-A5 regression: client_confirm_payment must read the captured amount
from the immutable Hold record, not from the mutable ``service.fare_estimate``
field. We assert by inspecting the source: the function must fetch the hold
via ``get_active_hold_by_reference`` and use its ``amount_usd`` for the
capture, instead of falling back to ``service.fare_final or fare_estimate``.
"""
from __future__ import annotations

import inspect

from application.services.mobility_service import MobilityService


def test_client_confirm_payment_uses_hold_snapshot():
    src = inspect.getsource(MobilityService.client_confirm_payment)
    assert "get_active_hold_by_reference" in src, (
        "client_confirm_payment must read the immutable hold (W-A5)"
    )
    assert 'hold_snapshot["amount_usd"]' in src, (
        "Captured fare must come from hold_snapshot['amount_usd']"
    )
    # The vulnerable fallback must be gone:
    assert "service.fare_final or service.fare_estimate" not in src, (
        "Mutable fare_estimate fallback still present in capture path"
    )
