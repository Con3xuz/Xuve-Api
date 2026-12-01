"""W-A1 regression: the Pago Móvil webhook must FAIL-CLOSED in production
when neither HMAC secret nor IP allowlist is configured.

Vulnerable code path: ``_verify_request`` returns silently after a warning,
allowing any unauthenticated POST to credit a wallet. Fixed code path:
raises HTTPException(503) when ``ENVIRONMENT=production`` and both
``PAGO_MOVIL_WEBHOOK_SECRET`` and ``PAGO_MOVIL_ALLOWED_IPS`` are empty.
"""
from __future__ import annotations

import importlib
import os

import pytest
from fastapi import HTTPException


@pytest.mark.asyncio
async def test_webhook_rejects_post_without_secret_in_production(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("PAGO_MOVIL_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("PAGO_MOVIL_ALLOWED_IPS", raising=False)

    import routes.webhook_routes as webhook_routes
    importlib.reload(webhook_routes)

    class _DummyRequest:
        class _Client:
            host = "8.8.8.8"
        client = _Client()
        headers: dict = {}

    with pytest.raises(HTTPException) as exc_info:
        await webhook_routes._verify_request(_DummyRequest(), b"{}")

    assert exc_info.value.status_code == 503, (
        "Production webhook must fail-closed when no security is configured"
    )


@pytest.mark.asyncio
async def test_webhook_allows_dev_mode_without_secret(monkeypatch):
    """Sanity check: development should not be blocked by the new contract."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("PAGO_MOVIL_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("PAGO_MOVIL_ALLOWED_IPS", raising=False)

    import routes.webhook_routes as webhook_routes
    importlib.reload(webhook_routes)

    class _DummyRequest:
        class _Client:
            host = "127.0.0.1"
        client = _Client()
        headers: dict = {}

    await webhook_routes._verify_request(_DummyRequest(), b"{}")  # must not raise
