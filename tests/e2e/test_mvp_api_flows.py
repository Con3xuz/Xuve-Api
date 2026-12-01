from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient

from routes.market_routes import get_market_service, router as market_router
from routes.service_routes import get_mobility_service, router as service_router
from routes.wallet_routes import (
    get_config_service,
    get_wallet_service,
    router as wallet_router,
)
from utils.auth import get_current_user

pytestmark = pytest.mark.asyncio

TOKEN_TO_USER: dict[str, dict[str, str]] = {
    "token-client": {
        "user_id": "00000000-0000-0000-0000-000000000401",
        "role": "cliente",
    },
    "token-driver": {
        "user_id": "00000000-0000-0000-0000-000000000402",
        "role": "conductor",
    },
    "token-delivery": {
        "user_id": "00000000-0000-0000-0000-000000000403",
        "role": "repartidor",
    },
    "token-store": {
        "user_id": "00000000-0000-0000-0000-000000000404",
        "role": "comercio",
    },
    "token-admin": {
        "user_id": "00000000-0000-0000-0000-000000000405",
        "role": "admin",
    },
}


class FakeConfigService:
    async def get_exchange_rate(self) -> float:
        return 50.0


class FakeWalletService:
    def __init__(self) -> None:
        self._recharge_requests_by_id: dict[str, dict[str, Any]] = {}
        self._recharge_requests_by_idem: dict[tuple[str, str], dict[str, Any]] = {}
        self._balances_by_user: dict[str, Decimal] = {}

    async def request_recharge(
        self,
        *,
        user_id: str,
        amount_bs: float,
        exchange_rate: float,
        payment_method: str,
        payment_reference: str,
        idempotency_key: str,
        wallet_type: str = "principal",
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        _ = wallet_type, auto_commit
        idem_key = (user_id, idempotency_key)
        existing = self._recharge_requests_by_idem.get(idem_key)
        if existing:
            return {
                "recharge": deepcopy(existing),
                "idempotent_replay": True,
                "credited": existing["status"] == "verified",
            }

        amount_usd = float(Decimal(str(amount_bs)) / Decimal(str(exchange_rate)))
        recharge_id = f"recharge-{uuid.uuid4().hex[:10]}"
        recharge = {
            "recharge_id": recharge_id,
            "user_id": user_id,
            "status": "pending_verification",
            "amount_bs": float(amount_bs),
            "amount_usd": amount_usd,
            "payment_method": payment_method,
            "payment_reference": payment_reference,
        }
        self._recharge_requests_by_id[recharge_id] = recharge
        self._recharge_requests_by_idem[idem_key] = recharge
        return {
            "recharge": deepcopy(recharge),
            "idempotent_replay": False,
            "credited": False,
        }

    async def approve_recharge(
        self,
        *,
        recharge_request_id: str,
        actor_user_id: str,
        provider_reference: str | None = None,
        auto_commit: bool = True,
    ) -> dict[str, Any]:
        _ = actor_user_id, provider_reference, auto_commit
        recharge = self._recharge_requests_by_id.get(recharge_request_id)
        if not recharge:
            raise HTTPException(status_code=404, detail="Recarga no encontrada")

        if recharge["status"] == "verified":
            return {
                "recharge": deepcopy(recharge),
                "idempotent_replay": True,
            }

        recharge["status"] = "verified"
        user_id = recharge["user_id"]
        current = self._balances_by_user.get(user_id, Decimal("0"))
        new_balance = current + Decimal(str(recharge["amount_usd"]))
        self._balances_by_user[user_id] = new_balance

        return {
            "recharge": deepcopy(recharge),
            "wallet": {
                "wallet_id": f"wallet-{user_id[-4:]}",
                "balance": float(new_balance),
            },
            "ledger_entry": {"transaction_id": f"ledger-{uuid.uuid4().hex[:10]}"},
            "idempotent_replay": False,
        }


class FakeMobilityService:
    def __init__(self) -> None:
        self._services: dict[str, dict[str, Any]] = {}
        self._assignments: dict[str, dict[str, Any]] = {}

    async def request_service(
        self,
        *,
        client_user_id: str,
        pickup_lat: float,
        pickup_lng: float,
        dropoff_lat: float,
        dropoff_lng: float,
        estimated_fare: float,
    ) -> dict[str, Any]:
        service_id = f"service-{uuid.uuid4().hex[:10]}"
        assignment_id = f"assignment-{uuid.uuid4().hex[:10]}"
        driver_id = TOKEN_TO_USER["token-driver"]["user_id"]

        service = {
            "service_id": service_id,
            "client_id": client_user_id,
            "driver_id": None,
            "status": "solicitado",
            "pickup_lat": pickup_lat,
            "pickup_lng": pickup_lng,
            "dropoff_lat": dropoff_lat,
            "dropoff_lng": dropoff_lng,
            "estimated_fare": estimated_fare,
            "fare": 0.0,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "started_at": None,
            "completed_at": None,
            "cancellation_reason": None,
        }
        assignment = {
            "assignment_id": assignment_id,
            "service_id": service_id,
            "driver_id": driver_id,
            "status": "pendiente",
            "offered_at": datetime.now(timezone.utc).isoformat(),
            "expires_at": None,
            "responded_at": None,
        }
        self._services[service_id] = service
        self._assignments[service_id] = assignment

        return {
            "service": deepcopy(service),
            "hold": {"hold_id": f"hold-{service_id}", "status": "active"},
            "assignments": [deepcopy(assignment)],
        }

    async def accept_assignment(self, *, service_id: str, driver_user_id: str) -> dict[str, Any]:
        service = self._services[service_id]
        assignment = self._assignments[service_id]
        assignment["status"] = "aceptado"
        assignment["responded_at"] = datetime.now(timezone.utc).isoformat()
        service["status"] = "asignado"
        service["driver_id"] = driver_user_id
        return {"service": deepcopy(service), "assignment": deepcopy(assignment)}

    async def start_service(self, *, service_id: str, driver_user_id: str) -> dict[str, Any]:
        service = self._services[service_id]
        service["status"] = "en_curso"
        service["driver_id"] = driver_user_id
        service["started_at"] = datetime.now(timezone.utc).isoformat()
        return {"service": deepcopy(service)}

    async def complete_service(
        self,
        *,
        service_id: str,
        actor_user_id: str,
        is_admin: bool,
        fare_override: float | None = None,
    ) -> dict[str, Any]:
        _ = is_admin
        service = self._services[service_id]
        final_fare = fare_override or service["estimated_fare"]
        service["status"] = "finalizado"
        service["driver_id"] = actor_user_id
        service["fare"] = float(final_fare)
        service["completed_at"] = datetime.now(timezone.utc).isoformat()
        return {
            "service": deepcopy(service),
            "hold_capture": {
                "hold": {"hold_id": f"hold-{service_id}", "status": "charged"}
            },
            "driver_payout": {"wallet": {"wallet_id": "wallet-driver", "balance": 25.0}},
        }

    async def list_active_services_for_client(self, *, client_user_id: str) -> list[dict[str, Any]]:
        return [
            deepcopy(service)
            for service in self._services.values()
            if service["client_id"] == client_user_id and service["status"] != "finalizado"
        ]

    async def list_pending_services_for_driver(self, *, driver_user_id: str) -> list[dict[str, Any]]:
        return [
            deepcopy(service)
            for service in self._services.values()
            if service.get("driver_id") in {None, driver_user_id}
        ]

    async def list_service_history_for_client(self, *, client_user_id: str) -> list[dict[str, Any]]:
        return [
            deepcopy(service)
            for service in self._services.values()
            if service["client_id"] == client_user_id
        ]

    async def set_provider_availability(
        self,
        *,
        driver_user_id: str,
        is_available: bool,
        current_lat: float | None = None,
        current_lon: float | None = None,
    ) -> dict[str, Any]:
        _ = current_lat, current_lon
        return {
            "driver_id": driver_user_id,
            "status": "online" if is_available else "offline",
            "last_seen_at": datetime.now(timezone.utc).isoformat(),
        }


class FakeMarketService:
    def __init__(self) -> None:
        self._stores: dict[str, dict[str, Any]] = {}
        self._products: dict[str, dict[str, Any]] = {}
        self._orders: dict[str, dict[str, Any]] = {}
        self._assignments: dict[str, dict[str, Any]] = {}

    async def create_store(
        self,
        *,
        owner_user_id: str,
        name: str,
        description: str | None = None,
    ) -> dict[str, Any]:
        store_id = f"store-{uuid.uuid4().hex[:10]}"
        store = {
            "store_id": store_id,
            "owner_id": owner_user_id,
            "name": name,
            "description": description,
            "is_active": True,
        }
        self._stores[store_id] = store
        return deepcopy(store)

    async def create_product(
        self,
        *,
        owner_user_id: str,
        store_id: str,
        name: str,
        price_usd: float,
        sku: str | None = None,
        description: str | None = None,
        is_available: bool = True,
    ) -> dict[str, Any]:
        _ = owner_user_id
        product_id = f"product-{uuid.uuid4().hex[:10]}"
        product = {
            "product_id": product_id,
            "store_id": store_id,
            "name": name,
            "sku": sku or f"sku-{uuid.uuid4().hex[:6]}",
            "description": description,
            "price_usd": price_usd,
            "is_available": is_available,
        }
        self._products[product_id] = product
        return deepcopy(product)

    async def create_order(
        self,
        *,
        client_user_id: str,
        store_id: str,
        items: list[dict[str, Any]],
        delivery_address: str | None,
        delivery_fee: float = 0,
        notes: str | None = None,
    ) -> dict[str, Any]:
        order_id = f"order-{uuid.uuid4().hex[:10]}"
        subtotal = sum(
            self._products[item["product_id"]]["price_usd"] * item["quantity"] for item in items
        )
        order = {
            "order_id": order_id,
            "client_id": client_user_id,
            "store_id": store_id,
            "driver_id": None,
            "assignment_status": None,
            "items": [
                {
                    "product_id": item["product_id"],
                    "quantity": item["quantity"],
                    "price_usd": self._products[item["product_id"]]["price_usd"],
                    "name": self._products[item["product_id"]]["name"],
                }
                for item in items
            ],
            "subtotal": float(subtotal),
            "delivery_fee": float(delivery_fee),
            "total_usd": float(subtotal + delivery_fee),
            "status": "aceptada",
            "delivery_address": delivery_address,
            "notes": notes,
        }
        self._orders[order_id] = order
        return {
            "order": deepcopy(order),
            "hold": {"hold_id": f"hold-{order_id}", "status": "active"},
        }

    async def list_pending_delivery_orders(self, *, limit: int = 50) -> list[dict[str, Any]]:
        _ = limit
        return [
            deepcopy(order)
            for order in self._orders.values()
            if order["status"] in {"aceptada", "preparando"}
        ]

    async def assign_delivery(self, *, order_id: str, driver_user_id: str) -> dict[str, Any]:
        order = self._orders[order_id]
        assignment = {
            "assignment_id": f"assignment-{uuid.uuid4().hex[:10]}",
            "order_id": order_id,
            "driver_id": driver_user_id,
            "status": "aceptado",
        }
        self._assignments[order_id] = assignment
        order["driver_id"] = driver_user_id
        order["assignment_status"] = "aceptado"
        order["status"] = "recogida"
        return {"order": deepcopy(order), "assignment": deepcopy(assignment)}

    async def complete_delivery(self, *, order_id: str, driver_user_id: str) -> dict[str, Any]:
        order = self._orders[order_id]
        assignment = self._assignments[order_id]
        assignment["status"] = "entregada"
        order["driver_id"] = driver_user_id
        order["assignment_status"] = "entregada"
        order["status"] = "entregada"
        return {
            "order": deepcopy(order),
            "assignment": deepcopy(assignment),
            "hold_capture": {"hold": {"hold_id": f"hold-{order_id}", "status": "charged"}},
            "store_payout": {"wallet": {"wallet_id": "wallet-store", "balance": 30.0}},
            "driver_payout": {"wallet": {"wallet_id": "wallet-delivery", "balance": 12.0}},
        }

    async def list_orders_for_client(
        self,
        *,
        client_user_id: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        _ = limit
        return [
            deepcopy(order)
            for order in self._orders.values()
            if order["client_id"] == client_user_id
        ]

    async def get_order(self, *, order_id: str) -> dict[str, Any]:
        return deepcopy(self._orders[order_id])

    async def list_stores(self, *, active_only: bool = True, limit: int = 100) -> list[dict[str, Any]]:
        _ = active_only, limit
        return [deepcopy(store) for store in self._stores.values()]

    async def get_store(self, *, store_id: str) -> dict[str, Any]:
        return deepcopy(self._stores[store_id])

    async def list_store_products(
        self,
        *,
        store_id: str,
        only_available: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        _ = limit
        products = [item for item in self._products.values() if item["store_id"] == store_id]
        if only_available:
            products = [item for item in products if item["is_available"]]
        return [deepcopy(item) for item in products]

    async def list_products(
        self,
        *,
        store_id: str | None = None,
        only_available: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        _ = limit
        products = list(self._products.values())
        if store_id:
            products = [item for item in products if item["store_id"] == store_id]
        if only_available:
            products = [item for item in products if item["is_available"]]
        return [deepcopy(item) for item in products]


async def _current_user_override(request: Request) -> dict[str, str]:
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated")

    token = auth_header.split(" ", maxsplit=1)[1].strip()
    user = TOKEN_TO_USER.get(token)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


@pytest.fixture
def e2e_app() -> FastAPI:
    app = FastAPI()
    app.include_router(wallet_router, prefix="/api")
    app.include_router(service_router, prefix="/api")
    app.include_router(market_router, prefix="/api")

    wallet_service = FakeWalletService()
    market_service = FakeMarketService()
    mobility_service = FakeMobilityService()
    config_service = FakeConfigService()

    app.dependency_overrides[get_current_user] = _current_user_override
    app.dependency_overrides[get_wallet_service] = lambda: wallet_service
    app.dependency_overrides[get_market_service] = lambda: market_service
    app.dependency_overrides[get_mobility_service] = lambda: mobility_service
    app.dependency_overrides[get_config_service] = lambda: config_service
    return app


@pytest_asyncio.fixture
async def e2e_client(e2e_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=e2e_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    e2e_app.dependency_overrides.clear()


async def test_wallet_recharge_and_admin_approval_flow(e2e_client: AsyncClient) -> None:
    recharge_response = await e2e_client.post(
        "/api/wallet/recharge",
        headers={
            "Authorization": "Bearer token-client",
            "Idempotency-Key": "idem-recharge-e2e-001",
        },
        json={
            "amount_bs": 500.0,
            "payment_method": "pago_movil",
            "reference": "pm-e2e-001",
        },
    )

    assert recharge_response.status_code == 200
    recharge_payload = recharge_response.json()
    assert recharge_payload["status"] == "pending_verification"
    recharge_id = recharge_payload["recharge_id"]

    approve_response = await e2e_client.post(
        f"/api/wallet/recharge/{recharge_id}/approve",
        headers={"Authorization": "Bearer token-admin"},
    )

    assert approve_response.status_code == 200
    approve_payload = approve_response.json()
    assert approve_payload["status"] == "verified"
    assert approve_payload["wallet"]["balance"] > 0


async def test_mobility_request_to_complete_flow(e2e_client: AsyncClient) -> None:
    request_response = await e2e_client.post(
        "/api/services/request",
        headers={"Authorization": "Bearer token-client"},
        json={
            "service_type": "ride",
            "pickup_lat": 8.5921,
            "pickup_lng": -71.1439,
            "dropoff_lat": 8.6021,
            "dropoff_lng": -71.1339,
            "estimated_fare": 9.0,
        },
    )

    assert request_response.status_code == 200
    service_payload = request_response.json()
    service_id = service_payload["service_id"]
    assert service_payload["status"] == "solicitado"

    accept_response = await e2e_client.post(
        f"/api/services/{service_id}/accept",
        headers={"Authorization": "Bearer token-driver"},
    )
    assert accept_response.status_code == 200
    assert accept_response.json()["service"]["status"] == "asignado"

    start_response = await e2e_client.post(
        f"/api/services/{service_id}/start",
        headers={"Authorization": "Bearer token-driver"},
    )
    assert start_response.status_code == 200
    assert start_response.json()["service"]["status"] == "en_curso"

    complete_response = await e2e_client.post(
        f"/api/services/{service_id}/complete",
        headers={"Authorization": "Bearer token-driver"},
        json={"fare": 9.5},
    )
    assert complete_response.status_code == 200
    complete_payload = complete_response.json()
    assert complete_payload["service"]["status"] == "finalizado"
    assert complete_payload["hold_capture"]["hold"]["status"] == "charged"
    assert complete_payload["driver_payout"]["wallet"]["wallet_id"] == "wallet-driver"


async def test_market_order_to_delivery_completion_flow(e2e_client: AsyncClient) -> None:
    store_response = await e2e_client.post(
        "/api/market/stores",
        headers={"Authorization": "Bearer token-store"},
        json={"name": "Tienda E2E", "description": "Market test"},
    )
    assert store_response.status_code == 200
    store_id = store_response.json()["store"]["store_id"]

    product_response = await e2e_client.post(
        "/api/market/products",
        headers={"Authorization": "Bearer token-store"},
        json={
            "store_id": store_id,
            "name": "Producto E2E",
            "price_usd": 5.0,
            "description": "Test product",
            "available": True,
        },
    )
    assert product_response.status_code == 200
    product_payload = product_response.json()["product"]
    product_id = product_payload["product_id"]
    assert product_payload["is_available"] is True
    assert "price" not in product_payload
    assert "available" not in product_payload

    order_response = await e2e_client.post(
        "/api/market/orders",
        headers={"Authorization": "Bearer token-client"},
        json={
            "store_id": store_id,
            "items": [{"product_id": product_id, "quantity": 2}],
            "delivery_lat": 8.5921,
            "delivery_lng": -71.1439,
            "delivery_address": "Av. Principal",
        },
    )
    assert order_response.status_code == 200
    order_payload = order_response.json()
    order_id = order_payload["order_id"]
    assert order_payload["status"] == "aceptada"
    assert "client_id" in order_payload
    assert "user_id" not in order_payload
    assert "total_amount" not in order_payload
    assert "price" not in order_payload["items"][0]

    pending_response = await e2e_client.get(
        "/api/market/delivery/pending",
        headers={"Authorization": "Bearer token-delivery"},
    )
    assert pending_response.status_code == 200
    deliveries = pending_response.json()["deliveries"]
    assert any(item["order_id"] == order_id for item in deliveries)

    accept_response = await e2e_client.post(
        f"/api/market/delivery/{order_id}/accept",
        headers={"Authorization": "Bearer token-delivery"},
    )
    assert accept_response.status_code == 200
    assert accept_response.json()["order"]["status"] == "recogida"

    complete_response = await e2e_client.post(
        f"/api/market/orders/{order_id}/complete",
        headers={"Authorization": "Bearer token-delivery"},
    )
    assert complete_response.status_code == 200
    complete_payload = complete_response.json()
    assert complete_payload["order"]["status"] == "entregada"
    assert complete_payload["store_payout"]["wallet"]["wallet_id"] == "wallet-store"
    assert complete_payload["driver_payout"]["wallet"]["wallet_id"] == "wallet-delivery"
