"""PII-A4 regression: ``_serialize_store`` exposes ``pago_movil`` only when
the caller opts in. Listings and anonymous lookups must omit phone, bank
and cedula entirely.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from application.services.market_service import MarketService


def _make_store():
    return SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001",
        owner_id="00000000-0000-0000-0000-0000000000aa",
        name="Comercio X",
        description="",
        is_active=True,
        rating_avg=None,
        total_ratings=0,
        created_at=None,
        updated_at=None,
        pago_movil_phone="04125551234",
        pago_movil_bank="Banesco",
        pago_movil_cedula="V-12345678",
    )


def test_default_serialization_hides_pago_movil():
    out = MarketService._serialize_store(_make_store())
    assert "pago_movil" not in out, (
        "Default _serialize_store must NOT leak pago_movil details"
    )


def test_opt_in_includes_pago_movil_payload():
    out = MarketService._serialize_store(_make_store(), include_payment_details=True)
    assert "pago_movil" in out
    assert out["pago_movil"]["phone"] == "04125551234"


def test_list_stores_does_not_pass_payment_details_flag():
    src = inspect.getsource(MarketService.list_stores)
    # The fix must NOT enable include_payment_details on listings.
    assert "include_payment_details=True" not in src, (
        "list_stores must not opt into pago_movil details (PII-A4)"
    )


def test_get_store_does_not_pass_payment_details_flag():
    src = inspect.getsource(MarketService.get_store)
    assert "include_payment_details=True" not in src, (
        "get_store must not opt into pago_movil details for anonymous viewers"
    )
