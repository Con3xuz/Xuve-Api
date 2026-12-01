from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from routes.wallet_routes import (
    get_config_service,
    get_wallet_service,
    router as wallet_router,
)
from utils.auth import get_current_user

pytestmark = pytest.mark.asyncio


@pytest.fixture
def wallet_user_context() -> dict[str, str]:
    return {
        "user_id": "00000000-0000-0000-0000-000000000101",
        "role": "cliente",
    }


@pytest.fixture
def wallet_test_app(wallet_user_context: dict[str, str]) -> FastAPI:
    app = FastAPI()
    app.include_router(wallet_router, prefix="/api")

    async def _current_user_override() -> dict[str, str]:
        return wallet_user_context

    app.dependency_overrides[get_current_user] = _current_user_override
    return app


@pytest.fixture
def override_wallet_service(wallet_test_app: FastAPI) -> Callable[[Any], None]:
    def _override(service: Any) -> None:
        wallet_test_app.dependency_overrides[get_wallet_service] = lambda: service

    return _override


@pytest.fixture
def override_config_service(wallet_test_app: FastAPI) -> Callable[[Any], None]:
    def _override(service: Any) -> None:
        wallet_test_app.dependency_overrides[get_config_service] = lambda: service

    return _override


@pytest_asyncio.fixture
async def wallet_client(wallet_test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=wallet_test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    wallet_test_app.dependency_overrides.clear()


async def test_recharge_requires_idempotency_key_header(
    wallet_client: AsyncClient,
    override_wallet_service: Callable[[Any], None],
    override_config_service: Callable[[Any], None],
) -> None:
    wallet_service = AsyncMock()
    config_service = AsyncMock()
    config_service.get_exchange_rate.return_value = 40.0
    override_wallet_service(wallet_service)
    override_config_service(config_service)

    response = await wallet_client.post(
        "/api/wallet/recharge",
        json={
            "amount_bs": 500.0,
            "payment_method": "pago_movil",
            "reference": "pm-001",
        },
    )

    assert response.status_code == 400
    assert "Idempotency-Key" in response.json()["detail"]
    wallet_service.request_recharge.assert_not_called()
    config_service.get_exchange_rate.assert_awaited_once()


async def test_recharge_returns_pending_operation_payload(
    wallet_client: AsyncClient,
    override_wallet_service: Callable[[Any], None],
    override_config_service: Callable[[Any], None],
) -> None:
    wallet_service = AsyncMock()
    wallet_service.request_recharge.return_value = {
        "recharge": {
            "recharge_id": "recharge-001",
            "status": "pending_verification",
        },
        "credited": False,
        "idempotent_replay": False,
    }
    config_service = AsyncMock()
    config_service.get_exchange_rate.return_value = 50.0
    override_wallet_service(wallet_service)
    override_config_service(config_service)

    response = await wallet_client.post(
        "/api/wallet/recharge",
        headers={"Idempotency-Key": "idem-recharge-001"},
        json={
            "amount_bs": 500.0,
            "payment_method": "pago_movil",
            "reference": "pm-001",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "pending_verification"
    assert payload["credited"] is False
    assert payload["idempotent_replay"] is False
    wallet_service.request_recharge.assert_awaited_once()


async def test_approve_recharge_requires_admin_role(
    wallet_client: AsyncClient,
    wallet_user_context: dict[str, str],
    override_wallet_service: Callable[[Any], None],
    override_config_service: Callable[[Any], None],
) -> None:
    wallet_service = AsyncMock()
    config_service = AsyncMock()
    override_wallet_service(wallet_service)
    override_config_service(config_service)

    wallet_user_context["role"] = "cliente"
    response = await wallet_client.post("/api/wallet/recharge/recharge-001/approve")

    assert response.status_code == 403
    assert response.json()["detail"] == "Solo administradores"
    wallet_service.approve_recharge.assert_not_called()


async def test_admin_can_approve_recharge_and_receive_settlement_payload(
    wallet_client: AsyncClient,
    wallet_user_context: dict[str, str],
    override_wallet_service: Callable[[Any], None],
    override_config_service: Callable[[Any], None],
) -> None:
    wallet_user_context["role"] = "admin"
    wallet_service = AsyncMock()
    wallet_service.approve_recharge.return_value = {
        "recharge": {
            "recharge_id": "recharge-001",
            "status": "verified",
        },
        "ledger_entry": {"transaction_id": "ledger-001"},
        "wallet": {"wallet_id": "wallet-001", "balance": 25.0},
        "idempotent_replay": False,
    }
    config_service = AsyncMock()
    override_wallet_service(wallet_service)
    override_config_service(config_service)

    response = await wallet_client.post(
        "/api/wallet/recharge/recharge-001/approve",
        params={"provider_reference": "provider-001"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "verified"
    assert payload["idempotent_replay"] is False
    assert payload["ledger_entry"]["transaction_id"] == "ledger-001"
    wallet_service.approve_recharge.assert_awaited_once()
