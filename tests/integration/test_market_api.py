from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from routes.market_routes import get_market_service, router as market_router
from utils.auth import get_current_user

pytestmark = pytest.mark.asyncio


@pytest.fixture
def market_user_context() -> dict[str, str]:
    return {
        "user_id": "00000000-0000-0000-0000-000000000301",
        "role": "cliente",
    }


@pytest.fixture
def market_test_app(market_user_context: dict[str, str]) -> FastAPI:
    app = FastAPI()
    app.include_router(market_router, prefix="/api")

    async def _current_user_override() -> dict[str, str]:
        return market_user_context

    app.dependency_overrides[get_current_user] = _current_user_override
    return app


@pytest.fixture
def override_market_service(market_test_app: FastAPI) -> Callable[[Any], None]:
    def _override(service: Any) -> None:
        market_test_app.dependency_overrides[get_market_service] = lambda: service

    return _override


@pytest_asyncio.fixture
async def market_client(market_test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=market_test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    market_test_app.dependency_overrides.clear()


async def test_create_store_requires_commercial_role(
    market_client: AsyncClient,
    market_user_context: dict[str, str],
    override_market_service: Callable[[Any], None],
) -> None:
    market_user_context["role"] = "cliente"
    market_service = AsyncMock()
    override_market_service(market_service)

    response = await market_client.post(
        "/api/market/stores",
        json={"name": "Farmacia Centro", "description": "Abierto 24h"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Solo comercios pueden crear tiendas"
    market_service.create_store.assert_not_called()


async def test_create_order_returns_order_with_hold(
    market_client: AsyncClient,
    override_market_service: Callable[[Any], None],
) -> None:
    market_service = AsyncMock()
    market_service.create_order.return_value = {
        "order": {
            "order_id": "order-001",
            "client_id": "00000000-0000-0000-0000-000000000301",
            "store_id": "store-001",
            "status": "creada",
            "items": [{"product_id": "product-001", "quantity": 2, "price_usd": 6.0}],
            "total_usd": 12.0,
            "delivery_fee": 0.0,
            "delivery_address": "Av. Principal",
            "notes": None,
        },
        "hold": {"hold_id": "hold-001", "status": "active"},
    }
    override_market_service(market_service)

    response = await market_client.post(
        "/api/market/orders",
        json={
            "store_id": "store-001",
            "items": [{"product_id": "product-001", "quantity": 2}],
            "delivery_lat": 8.59,
            "delivery_lng": -71.14,
            "delivery_address": "Av. Principal",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["order_id"] == "order-001"
    assert payload["hold"]["hold_id"] == "hold-001"
    assert payload["client_id"] == "00000000-0000-0000-0000-000000000301"
    assert payload["total_usd"] == 12.0
    assert payload["items"][0]["price_usd"] == 6.0
    assert "user_id" not in payload
    assert "total_amount" not in payload
    assert "price" not in payload["items"][0]
    market_service.create_order.assert_awaited_once()


async def test_pending_deliveries_requires_delivery_role(
    market_client: AsyncClient,
    market_user_context: dict[str, str],
    override_market_service: Callable[[Any], None],
) -> None:
    market_user_context["role"] = "cliente"
    market_service = AsyncMock()
    override_market_service(market_service)

    response = await market_client.get("/api/market/delivery/pending")

    assert response.status_code == 403
    assert response.json()["detail"] == "Solo repartidores pueden ver pedidos pendientes"
    market_service.list_pending_delivery_orders.assert_not_called()


async def test_delivery_accept_returns_assignment_payload(
    market_client: AsyncClient,
    market_user_context: dict[str, str],
    override_market_service: Callable[[Any], None],
) -> None:
    market_user_context["role"] = "repartidor"
    market_user_context["user_id"] = "00000000-0000-0000-0000-000000000302"

    market_service = AsyncMock()
    market_service.assign_delivery.return_value = {
        "order": {"order_id": "order-001", "status": "recogida"},
        "assignment": {"assignment_id": "assign-001", "status": "aceptado"},
    }
    override_market_service(market_service)

    response = await market_client.post("/api/market/delivery/order-001/accept")

    assert response.status_code == 200
    payload = response.json()
    assert payload["order"]["status"] == "recogida"
    assert payload["assignment"]["assignment_id"] == "assign-001"
    market_service.assign_delivery.assert_awaited_once()


async def test_get_products_returns_canonical_fields_without_legacy_aliases(
    market_client: AsyncClient,
    override_market_service: Callable[[Any], None],
) -> None:
    market_service = AsyncMock()
    market_service.list_products.return_value = [
        {
            "product_id": "product-001",
            "store_id": "store-001",
            "name": "Agua",
            "description": "500ml",
            "price_usd": 1.5,
            "is_available": True,
        }
    ]
    override_market_service(market_service)

    response = await market_client.get("/api/market/products")

    assert response.status_code == 200
    payload = response.json()
    assert payload[0]["price_usd"] == 1.5
    assert payload[0]["is_available"] is True
    assert "price" not in payload[0]
    assert "available" not in payload[0]
    market_service.list_products.assert_awaited_once()
