from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from infrastructure.models.market import DeliveryAssignment, Order, OrderItem, Product, Store


class MarketRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_store(
        self,
        *,
        owner_id: uuid.UUID,
        name: str,
        description: str | None = None,
        category: str = "general",
        address: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        phone: str | None = None,
        image_url: str | None = None,
        is_active: bool = True,
        is_open: bool = True,
    ) -> Store:
        store = Store(
            owner_id=owner_id,
            name=name,
            description=description,
            category=category or "general",
            address=address,
            lat=lat,
            lon=lon,
            phone=phone,
            image_url=image_url,
            is_active=is_active,
            is_open=is_open,
        )
        self.session.add(store)
        await self.session.flush()
        await self.session.refresh(store)
        return store

    async def get_store_by_id(
        self,
        *,
        store_id: uuid.UUID,
        for_update: bool = False,
    ) -> Store | None:
        stmt = select(Store).where(Store.id == store_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_store_by_owner(
        self,
        *,
        owner_id: uuid.UUID,
        active_only: bool = False,
    ) -> Store | None:
        stmt = select(Store).where(Store.owner_id == owner_id).order_by(Store.created_at.desc())
        if active_only:
            stmt = stmt.where(Store.is_active.is_(True))
        result = await self.session.execute(stmt.limit(1))
        return result.scalar_one_or_none()

    async def list_stores(
        self,
        *,
        active_only: bool = True,
        limit: int = 100,
    ) -> list[Store]:
        stmt = select(Store).order_by(Store.created_at.desc()).limit(limit)
        if active_only:
            stmt = stmt.where(Store.is_active.is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create_product(
        self,
        *,
        store_id: uuid.UUID,
        sku: str,
        name: str,
        description: str | None,
        price: Decimal,
        category: str | None = None,
        image_url: str | None = None,
        stock: int | None = None,
        is_available: bool = True,
    ) -> Product:
        product = Product(
            store_id=store_id,
            sku=sku,
            name=name,
            description=description,
            category=category,
            image_url=image_url,
            stock=stock,
            price=price,
            is_available=is_available,
        )
        self.session.add(product)
        await self.session.flush()
        await self.session.refresh(product)
        return product

    async def get_product_by_id(
        self,
        *,
        product_id: uuid.UUID,
        for_update: bool = False,
    ) -> Product | None:
        stmt = select(Product).where(Product.id == product_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_products_for_store(
        self,
        *,
        store_id: uuid.UUID,
        only_available: bool = True,
        limit: int = 200,
    ) -> list[Product]:
        stmt = (
            select(Product)
            .where(Product.store_id == store_id)
            .order_by(Product.created_at.desc())
            .limit(limit)
        )
        if only_available:
            stmt = stmt.where(Product.is_available.is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_products(
        self,
        *,
        store_id: uuid.UUID | None = None,
        only_available: bool = True,
        limit: int = 200,
    ) -> list[Product]:
        stmt = select(Product).order_by(Product.created_at.desc()).limit(limit)
        if store_id:
            stmt = stmt.where(Product.store_id == store_id)
        if only_available:
            stmt = stmt.where(Product.is_available.is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_products_by_ids(
        self,
        *,
        product_ids: list[uuid.UUID],
        only_available: bool = True,
    ) -> list[Product]:
        if not product_ids:
            return []
        stmt = select(Product).where(Product.id.in_(product_ids))
        if only_available:
            stmt = stmt.where(Product.is_available.is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create_order(
        self,
        *,
        client_id: uuid.UUID,
        store_id: uuid.UUID,
        subtotal: Decimal,
        delivery_fee: Decimal,
        total_amount: Decimal,
        delivery_address: str | None,
        delivery_lat: float | None = None,
        delivery_lon: float | None = None,
        delivery_reference: str | None = None,
        payment_method: str = "pago_movil",
        notes: str | None = None,
        status: str = "creada",
    ) -> Order:
        order = Order(
            client_id=client_id,
            store_id=store_id,
            status=status,
            subtotal=subtotal,
            delivery_fee=delivery_fee,
            total_amount=total_amount,
            delivery_address=delivery_address,
            delivery_lat=delivery_lat,
            delivery_lon=delivery_lon,
            delivery_reference=delivery_reference,
            payment_method=payment_method,
            notes=notes,
        )
        self.session.add(order)
        await self.session.flush()
        await self.session.refresh(order)
        return order

    async def get_order_by_id(
        self,
        *,
        order_id: uuid.UUID,
        for_update: bool = False,
        include_items: bool = True,
    ) -> Order | None:
        stmt = select(Order).where(Order.id == order_id)
        if include_items:
            stmt = stmt.options(selectinload(Order.items))
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_orders_for_client(
        self,
        *,
        client_id: uuid.UUID,
        limit: int = 100,
    ) -> list[Order]:
        stmt = (
            select(Order)
            .where(Order.client_id == client_id)
            .options(selectinload(Order.items))
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def reject_other_delivery_assignments(
        self,
        *,
        order_id: uuid.UUID,
        accepted_driver_id: uuid.UUID,
    ) -> None:
        now = datetime.now(timezone.utc)
        assignments = await self.list_delivery_assignments_for_order(order_id=order_id)
        for assignment in assignments:
            if assignment.driver_id == accepted_driver_id:
                continue
            if assignment.status == "pendiente":
                assignment.status = "rechazado"
                assignment.responded_at = now
        await self.session.flush()

    async def list_orders_for_store(
        self,
        *,
        store_id: uuid.UUID,
        statuses: list[str] | None = None,
        limit: int = 100,
    ) -> list[Order]:
        stmt = (
            select(Order)
            .where(Order.store_id == store_id)
            .options(selectinload(Order.items))
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        if statuses:
            stmt = stmt.where(Order.status.in_(statuses))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_order_status(
        self,
        *,
        order: Order,
        status: str,
    ) -> Order:
        order.status = status
        await self.session.flush()
        await self.session.refresh(order)
        return order

    async def create_order_item(
        self,
        *,
        order_id: uuid.UUID,
        product_id: uuid.UUID | None,
        product_name: str,
        unit_price: Decimal,
        quantity: int,
    ) -> OrderItem:
        item = OrderItem(
            order_id=order_id,
            product_id=product_id,
            product_name=product_name,
            unit_price=unit_price,
            quantity=quantity,
        )
        self.session.add(item)
        await self.session.flush()
        await self.session.refresh(item)
        return item

    async def list_order_items(self, *, order_id: uuid.UUID) -> list[OrderItem]:
        stmt = select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.created_at.asc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create_delivery_assignment(
        self,
        *,
        order_id: uuid.UUID,
        driver_id: uuid.UUID,
        status: str = "pendiente",
        responded_at: datetime | None = None,
    ) -> DeliveryAssignment:
        assignment = DeliveryAssignment(
            order_id=order_id,
            driver_id=driver_id,
            status=status,
            responded_at=responded_at,
        )
        self.session.add(assignment)
        await self.session.flush()
        await self.session.refresh(assignment)
        return assignment

    async def get_delivery_assignment(
        self,
        *,
        order_id: uuid.UUID,
        driver_id: uuid.UUID | None = None,
        for_update: bool = False,
    ) -> DeliveryAssignment | None:
        stmt = select(DeliveryAssignment).where(DeliveryAssignment.order_id == order_id)
        if driver_id is not None:
            stmt = stmt.where(DeliveryAssignment.driver_id == driver_id)
        stmt = stmt.order_by(DeliveryAssignment.created_at.desc()).limit(1)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_delivery_assignments_for_order(
        self,
        *,
        order_id: uuid.UUID,
    ) -> list[DeliveryAssignment]:
        stmt = (
            select(DeliveryAssignment)
            .where(DeliveryAssignment.order_id == order_id)
            .order_by(DeliveryAssignment.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_latest_delivery_assignments_for_orders(
        self,
        *,
        order_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, DeliveryAssignment]:
        if not order_ids:
            return {}
        stmt = (
            select(DeliveryAssignment)
            .where(DeliveryAssignment.order_id.in_(order_ids))
            .order_by(
                DeliveryAssignment.order_id.asc(),
                DeliveryAssignment.created_at.desc(),
            )
        )
        result = await self.session.execute(stmt)
        assignments = list(result.scalars().all())
        latest_by_order: dict[uuid.UUID, DeliveryAssignment] = {}
        for assignment in assignments:
            latest_by_order.setdefault(assignment.order_id, assignment)
        return latest_by_order

    async def list_pending_delivery_orders(self, *, limit: int = 50) -> list[Order]:
        stmt = (
            select(Order)
            .where(Order.status.in_(("aceptada", "pagado_comercio", "preparando")))
            .options(selectinload(Order.items))
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_delivery_assignment_status(
        self,
        *,
        assignment: DeliveryAssignment,
        status: str,
        responded_at: datetime | None = None,
    ) -> DeliveryAssignment:
        assignment.status = status
        assignment.responded_at = responded_at
        await self.session.flush()
        await self.session.refresh(assignment)
        return assignment
