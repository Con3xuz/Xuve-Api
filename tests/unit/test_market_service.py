from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from application.services.market_service import MarketService, OrderStateError

pytestmark = pytest.mark.asyncio


def _build_order(
    *,
    order_id: uuid.UUID,
    client_id: uuid.UUID,
    store_id: uuid.UUID,
    status: str,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=order_id,
        client_id=client_id,
        store_id=store_id,
        subtotal=Decimal("12.50"),
        delivery_fee=Decimal("2.00"),
        total_amount=Decimal("14.50"),
        status=status,
        delivery_address="Av. Las Americas",
        notes=None,
        created_at=now,
        updated_at=now,
        items=[],
    )


def _build_store(*, store_id: uuid.UUID, owner_id: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(
        id=store_id,
        owner_id=owner_id,
        is_active=True,
        name="Store Test",
        description=None,
        created_at=None,
        updated_at=None,
    )


def _build_assignment(
    *,
    order_id: uuid.UUID,
    driver_id: uuid.UUID,
    status: str = "aceptado",
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=uuid.uuid4(),
        order_id=order_id,
        driver_id=driver_id,
        status=status,
        assigned_at=now,
        responded_at=now,
        created_at=now,
    )


def _build_order_item(*, price: Decimal, quantity: int) -> SimpleNamespace:
    return SimpleNamespace(
        product_id=uuid.uuid4(),
        product_name="Producto test",
        unit_price=price,
        quantity=quantity,
    )


def _build_product(*, store_id: uuid.UUID) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=uuid.uuid4(),
        store_id=store_id,
        sku="sku-1",
        name="Producto unitario",
        description="Desc",
        price=Decimal("7.50"),
        is_available=True,
        created_at=now,
        updated_at=now,
    )


async def test_accept_order_applies_single_transition_to_aceptada(
    async_session_mock: AsyncMock,
) -> None:
    owner_id = uuid.uuid4()
    client_id = uuid.uuid4()
    store_id = uuid.uuid4()
    order_id = uuid.uuid4()

    order = _build_order(
        order_id=order_id,
        client_id=client_id,
        store_id=store_id,
        status="creada",
    )
    store = _build_store(store_id=store_id, owner_id=owner_id)

    market_repository = AsyncMock()
    market_repository.get_order_by_id.return_value = order
    market_repository.get_store_by_id.return_value = store

    async def _update_order_status(*, order: SimpleNamespace, status: str) -> SimpleNamespace:
        order.status = status
        return order

    market_repository.update_order_status.side_effect = _update_order_status

    service = MarketService(
        session=async_session_mock,
        market_repository=market_repository,
        wallet_service=AsyncMock(),
    )

    result = await service.accept_order(
        order_id=str(order_id),
        actor_user_id=str(owner_id),
    )

    assert result["transitions"] == ["aceptada"]
    assert result["order"]["status"] == "aceptada"
    assert market_repository.update_order_status.await_count == 1
    async_session_mock.commit.assert_awaited_once()


async def test_list_orders_for_client_uses_batch_assignment_lookup(
    async_session_mock: AsyncMock,
) -> None:
    client_id = uuid.uuid4()
    store_id = uuid.uuid4()
    order_1 = _build_order(
        order_id=uuid.uuid4(),
        client_id=client_id,
        store_id=store_id,
        status="aceptada",
    )
    order_2 = _build_order(
        order_id=uuid.uuid4(),
        client_id=client_id,
        store_id=store_id,
        status="recogida",
    )
    assignment = _build_assignment(order_id=order_1.id, driver_id=uuid.uuid4())

    market_repository = AsyncMock()
    market_repository.list_orders_for_client.return_value = [order_1, order_2]
    market_repository.list_latest_delivery_assignments_for_orders.return_value = {
        order_1.id: assignment
    }

    service = MarketService(
        session=async_session_mock,
        market_repository=market_repository,
        wallet_service=AsyncMock(),
    )

    payload = await service.list_orders_for_client(
        client_user_id=str(client_id),
        limit=50,
    )

    market_repository.list_latest_delivery_assignments_for_orders.assert_awaited_once_with(
        order_ids=[order_1.id, order_2.id]
    )
    market_repository.get_delivery_assignment.assert_not_called()
    assert payload[0]["driver_id"] == str(assignment.driver_id)
    assert payload[1]["driver_id"] is None


async def test_assign_delivery_rejects_invalid_order_status(
    async_session_mock: AsyncMock,
) -> None:
    client_id = uuid.uuid4()
    store_id = uuid.uuid4()
    order_id = uuid.uuid4()
    driver_id = uuid.uuid4()

    order = _build_order(
        order_id=order_id,
        client_id=client_id,
        store_id=store_id,
        status="creada",
    )

    market_repository = AsyncMock()
    market_repository.get_order_by_id.return_value = order

    service = MarketService(
        session=async_session_mock,
        market_repository=market_repository,
        wallet_service=AsyncMock(),
    )

    with pytest.raises(OrderStateError):
        await service.assign_delivery(
            order_id=str(order_id),
            driver_user_id=str(driver_id),
        )

    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_awaited_once()


async def test_list_orders_for_client_returns_canonical_fields_without_legacy_aliases(
    async_session_mock: AsyncMock,
) -> None:
    client_id = uuid.uuid4()
    store_id = uuid.uuid4()
    order = _build_order(
        order_id=uuid.uuid4(),
        client_id=client_id,
        store_id=store_id,
        status="aceptada",
    )
    order.items = [_build_order_item(price=Decimal("4.25"), quantity=2)]
    assignment = _build_assignment(order_id=order.id, driver_id=uuid.uuid4())

    market_repository = AsyncMock()
    market_repository.list_orders_for_client.return_value = [order]
    market_repository.list_latest_delivery_assignments_for_orders.return_value = {
        order.id: assignment
    }

    service = MarketService(
        session=async_session_mock,
        market_repository=market_repository,
        wallet_service=AsyncMock(),
    )

    payload = await service.list_orders_for_client(
        client_user_id=str(client_id),
        limit=10,
    )

    order_payload = payload[0]
    assert "client_id" in order_payload
    assert "user_id" not in order_payload
    assert "total_usd" in order_payload
    assert "total_amount" not in order_payload
    assert "price_usd" in order_payload["items"][0]
    assert "price" not in order_payload["items"][0]


async def test_list_products_returns_canonical_fields_without_legacy_aliases(
    async_session_mock: AsyncMock,
) -> None:
    store_id = uuid.uuid4()
    market_repository = AsyncMock()
    market_repository.list_products.return_value = [_build_product(store_id=store_id)]

    service = MarketService(
        session=async_session_mock,
        market_repository=market_repository,
        wallet_service=AsyncMock(),
    )

    payload = await service.list_products(store_id=None, only_available=True, limit=20)

    product_payload = payload[0]
    assert "price_usd" in product_payload
    assert "price" not in product_payload
    assert "is_available" in product_payload
    assert "available" not in product_payload
