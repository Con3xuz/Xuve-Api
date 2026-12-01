"""W-A7 regression: monetary values are exposed as decimal strings to avoid
IEEE-754 precision loss in clients. We test the helper directly and verify
that wallet/ledger serializers include the canonical ``*_decimal`` fields.
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from application.services.wallet_service import WalletService


def test_money_str_round_trip():
    assert WalletService._money_str(Decimal("10.25")) == "10.25"
    assert WalletService._money_str("10.299999") == "10.30"
    assert WalletService._money_str(None) is None


def test_serialize_wallet_includes_balance_decimal():
    wallet = SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001",
        user_id="00000000-0000-0000-0000-000000000abc",
        wallet_type="principal",
        currency_code="USD",
        balance=Decimal("125.42"),
        is_active=True,
        created_at=None,
        updated_at=None,
    )
    out = WalletService._serialize_wallet(wallet)
    assert out["balance_decimal"] == "125.42"
    # Legacy float still present for backwards compatibility.
    assert "balance" in out


def test_serialize_ledger_entry_includes_amount_decimal():
    entry = SimpleNamespace(
        id="00000000-0000-0000-0000-000000000010",
        amount=Decimal("-50.00"),
        entry_type="WITHDRAW",
        reference_id=None,
        description="",
        created_at=None,
    )
    out = WalletService._serialize_ledger_entry(entry, user_id="user-1")
    assert out["amount_usd_decimal"] == "-50.00"
