from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.wallet_service import WalletService
from infrastructure.models.identity import User as IdentityUser
from infrastructure.models.market import DeliveryAssignment, Order, OrderItem, Product, Store
from infrastructure.repositories.market_repository import MarketRepository
from utils.cache import (
    DEFAULT_TTL_SECONDS as _CACHE_TTL,
    cache_get_or_set,
    cache_invalidate_prefix,
)
from utils.observability import get_logger, log_event

# S-A1: prefijos de caché para listados de alta lectura.
_STORES_CACHE_PREFIX = "market:stores:"
_PRODUCTS_CACHE_PREFIX = "market:products:"

MONEY_QUANT = Decimal("0.01")
ORDER_ACCEPT_ALLOWED_STATUSES = {"creada"}
ORDER_ASSIGN_ALLOWED_STATUSES  = {"aceptada", "pagado_comercio", "preparando"}
ORDER_CONFIRM_PAYMENT_STATUSES = {"aceptada"}          # comercio confirma cobro P2P
ORDER_CONFIRM_FEE_STATUSES     = {"recogida"}          # repartidor confirma cobro P2P
ORDER_COMPLETE_ALLOWED_STATUSES = {"recogida"}
ORDER_CONFIRM_RECEIPT_STATUSES = {"entregada"}         # cliente confirma recepción
ASSIGNMENT_TERMINAL_STATUSES = {"entregada", "cancelada"}
logger = get_logger(__name__)


class MarketServiceError(Exception):
    """Base market service error."""


class StoreNotFoundError(MarketServiceError):
    pass


class ProductNotFoundError(MarketServiceError):
    pass


class OrderNotFoundError(MarketServiceError):
    pass


class UnauthorizedActionError(MarketServiceError):
    pass


class InvalidOrderError(MarketServiceError):
    pass


class OrderStateError(MarketServiceError):
    pass


class MarketService:
    def __init__(
        self,
        session: AsyncSession,
        market_repository: MarketRepository,
        wallet_service: WalletService,
    ):
        self.session = session
        self.market_repository = market_repository
        self.wallet_service = wallet_service

    async def create_store(
        self,
        *,
        owner_user_id: str,
        name: str,
        description: str | None = None,
        category: str = "general",
        address: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        phone: str | None = None,
        image_url: str | None = None,
    ) -> dict[str, Any]:
        owner_uuid = self._parse_uuid(owner_user_id)
        create_kwargs: dict[str, Any] = {
            "owner_id": owner_uuid,
            "name": name.strip(),
            "description": description.strip() if description else None,
            "is_active": True,
        }
        if category and category != "general":
            create_kwargs["category"] = category.strip().lower()
        if address:
            create_kwargs["address"] = address.strip()
        if lat is not None:
            create_kwargs["lat"] = float(lat)
        if lon is not None:
            create_kwargs["lon"] = float(lon)
        if phone:
            create_kwargs["phone"] = phone.strip()
        if image_url:
            create_kwargs["image_url"] = image_url.strip()

        try:
            store = await self.market_repository.create_store(**create_kwargs)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        await cache_invalidate_prefix(_STORES_CACHE_PREFIX)
        return self._serialize_store(store, include_payment_details=True)

    async def get_my_store(self, *, owner_user_id: str) -> dict[str, Any] | None:
        owner_uuid = self._parse_uuid(owner_user_id)
        store = await self.market_repository.get_store_by_owner(
            owner_id=owner_uuid,
            active_only=False,
        )
        if not store:
            return None
        return self._serialize_store(store, include_payment_details=True)

    async def update_store(
        self,
        *,
        store_id: str,
        owner_user_id: str,
        name: str | None = None,
        description: str | None = None,
        category: str | None = None,
        address: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        phone: str | None = None,
        image_url: str | None = None,
        is_open: bool | None = None,
    ) -> dict[str, Any]:
        store_uuid = self._parse_uuid(store_id)
        owner_uuid = self._parse_uuid(owner_user_id)
        try:
            store = await self.market_repository.get_store_by_id(
                store_id=store_uuid, for_update=True
            )
            if not store:
                raise StoreNotFoundError("Tienda no encontrada")
            if store.owner_id != owner_uuid:
                raise UnauthorizedActionError("Solo el dueño puede editar la tienda")
            if name is not None and name.strip():
                store.name = name.strip()
            if description is not None:
                store.description = description.strip() or None
            if category is not None and category.strip():
                store.category = category.strip().lower()
            if address is not None:
                store.address = address.strip() or None
            if lat is not None:
                store.lat = float(lat)
            if lon is not None:
                store.lon = float(lon)
            if phone is not None:
                store.phone = phone.strip() or None
            if image_url is not None:
                store.image_url = image_url.strip() or None
            if is_open is not None:
                store.is_open = bool(is_open)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        await cache_invalidate_prefix(_STORES_CACHE_PREFIX)
        return self._serialize_store(store, include_payment_details=True)

    async def list_stores(self, *, active_only: bool = True, limit: int = 100) -> list[dict[str, Any]]:
        # S-A1: hot path. El listado público no cambia segundo a segundo;
        # cachearlo TTL=60s reduce 90%+ las queries cuando hay 10k clientes
        # buscando comercios al mismo tiempo.
        cache_key = f"{_STORES_CACHE_PREFIX}active={active_only}:limit={limit}"

        async def _factory() -> list[dict[str, Any]]:
            stores = await self.market_repository.list_stores(
                active_only=active_only, limit=limit
            )
            # PII-A4: listado público — sin teléfonos ni cédulas.
            return [self._serialize_store(store) for store in stores]

        return await cache_get_or_set(cache_key, _factory, ttl=_CACHE_TTL)

    async def get_store(self, *, store_id: str) -> dict[str, Any]:
        store_uuid = self._parse_uuid(store_id)
        store = await self.market_repository.get_store_by_id(store_id=store_uuid)
        if not store:
            raise StoreNotFoundError("Tienda no encontrada")
        # PII-A4: detalle público — sin teléfonos ni cédulas.
        return self._serialize_store(store)

    async def create_product(
        self,
        *,
        owner_user_id: str,
        store_id: str,
        name: str,
        price_usd: float | Decimal,
        sku: str | None = None,
        description: str | None = None,
        category: str | None = None,
        image_url: str | None = None,
        stock: int | None = None,
        is_available: bool = True,
    ) -> dict[str, Any]:
        owner_uuid = self._parse_uuid(owner_user_id)
        store_uuid = self._parse_uuid(store_id)
        price = self._money(price_usd)
        if price <= 0:
            raise InvalidOrderError("Precio inválido")

        try:
            store = await self.market_repository.get_store_by_id(store_id=store_uuid, for_update=True)
            if not store:
                raise StoreNotFoundError("Tienda no encontrada")
            if store.owner_id != owner_uuid:
                raise UnauthorizedActionError("Solo el dueño de la tienda puede crear productos")

            safe_sku = (sku or f"sku_{uuid.uuid4().hex[:10]}").strip()
            prod_kwargs: dict[str, Any] = {
                "store_id": store.id,
                "sku": safe_sku,
                "name": name.strip(),
                "description": description.strip() if description else None,
                "price": price,
                "is_available": is_available,
            }
            if category is not None:
                prod_kwargs["category"] = category.strip().lower() or None
            if image_url is not None:
                prod_kwargs["image_url"] = image_url.strip() or None
            if stock is not None:
                prod_kwargs["stock"] = int(stock)

            product = await self.market_repository.create_product(**prod_kwargs)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        await cache_invalidate_prefix(_PRODUCTS_CACHE_PREFIX)
        return self._serialize_product(product)

    async def update_product(
        self,
        *,
        product_id: str,
        owner_user_id: str,
        name: str | None = None,
        price_usd: float | Decimal | None = None,
        description: str | None = None,
        category: str | None = None,
        image_url: str | None = None,
        stock: int | None = None,
        is_available: bool | None = None,
    ) -> dict[str, Any]:
        product_uuid = self._parse_uuid(product_id)
        owner_uuid = self._parse_uuid(owner_user_id)
        try:
            product = await self.market_repository.get_product_by_id(
                product_id=product_uuid, for_update=True
            )
            if not product:
                raise ProductNotFoundError("Producto no encontrado")
            store = await self.market_repository.get_store_by_id(store_id=product.store_id)
            if not store or store.owner_id != owner_uuid:
                raise UnauthorizedActionError("Solo el dueño de la tienda puede editar este producto")

            if name is not None and name.strip():
                product.name = name.strip()
            if price_usd is not None:
                new_price = self._money(price_usd)
                if new_price <= 0:
                    raise InvalidOrderError("Precio inválido")
                product.price = new_price
            if description is not None:
                product.description = description.strip() or None
            if category is not None:
                product.category = category.strip().lower() or None
            if image_url is not None:
                product.image_url = image_url.strip() or None
            if stock is not None:
                product.stock = int(stock)
            if is_available is not None:
                product.is_available = bool(is_available)

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        await cache_invalidate_prefix(_PRODUCTS_CACHE_PREFIX)
        return self._serialize_product(product)

    async def get_product(self, *, product_id: str) -> dict[str, Any]:
        product_uuid = self._parse_uuid(product_id)
        product = await self.market_repository.get_product_by_id(product_id=product_uuid)
        if not product:
            raise ProductNotFoundError("Producto no encontrado")
        return self._serialize_product(product)

    async def list_products(
        self,
        *,
        store_id: str | None = None,
        only_available: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        # S-A1: cache global de productos — incluye el ``store_id`` en la
        # key para que la invalidación ``market:products:`` limpie todas
        # las variantes en un solo SCAN.
        store_uuid = self._parse_uuid(store_id) if store_id else None
        cache_key = (
            f"{_PRODUCTS_CACHE_PREFIX}global:"
            f"store={store_id or 'all'}:avail={only_available}:limit={limit}"
        )

        async def _factory() -> list[dict[str, Any]]:
            products = await self.market_repository.list_products(
                store_id=store_uuid,
                only_available=only_available,
                limit=limit,
            )
            return [self._serialize_product(product) for product in products]

        return await cache_get_or_set(cache_key, _factory, ttl=_CACHE_TTL)

    async def list_store_products(
        self,
        *,
        store_id: str,
        only_available: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        store_uuid = self._parse_uuid(store_id)
        cache_key = (
            f"{_PRODUCTS_CACHE_PREFIX}store={store_id}:"
            f"avail={only_available}:limit={limit}"
        )

        async def _factory() -> list[dict[str, Any]]:
            products = await self.market_repository.list_products_for_store(
                store_id=store_uuid,
                only_available=only_available,
                limit=limit,
            )
            return [self._serialize_product(product) for product in products]

        return await cache_get_or_set(cache_key, _factory, ttl=_CACHE_TTL)

    async def create_order(
        self,
        *,
        client_user_id: str,
        store_id: str,
        items: list[dict[str, Any]],
        delivery_address: str | None,
        delivery_lat: float | None = None,
        delivery_lon: float | None = None,
        delivery_reference: str | None = None,
        payment_method: str = "pago_movil",
        delivery_fee: float | Decimal = Decimal("1.50"),
        notes: str | None = None,
    ) -> dict[str, Any]:
        if not items:
            raise InvalidOrderError("La orden debe incluir al menos un item")

        client_uuid = self._parse_uuid(client_user_id)
        store_uuid = self._parse_uuid(store_id)
        delivery_fee_value = self._money(delivery_fee)
        if delivery_fee_value < 0:
            raise InvalidOrderError("Costo de delivery inválido")
        normalized_method = (payment_method or "pago_movil").strip().lower()
        if normalized_method not in {"wallet", "pago_movil", "efectivo"}:
            normalized_method = "pago_movil"

        product_ids: list[uuid.UUID] = []
        qty_by_product: dict[uuid.UUID, int] = {}
        for item in items:
            product_id = self._parse_uuid(item.get("product_id"))
            quantity = int(item.get("quantity", 0))
            if quantity <= 0:
                raise InvalidOrderError("Cantidad inválida en items")
            product_ids.append(product_id)
            qty_by_product[product_id] = qty_by_product.get(product_id, 0) + quantity
        unique_product_ids = list(qty_by_product.keys())

        try:
            store = await self.market_repository.get_store_by_id(store_id=store_uuid, for_update=True)
            if not store or not store.is_active or not getattr(store, "is_open", True):
                raise StoreNotFoundError("Tienda cerrada o no disponible")

            products = await self.market_repository.list_products_by_ids(
                product_ids=unique_product_ids,
                only_available=True,
            )
            products_map = {product.id: product for product in products}
            if len(products_map) != len(unique_product_ids):
                raise ProductNotFoundError("Uno o más productos no están disponibles")

            subtotal = Decimal("0.00")
            normalized_items: list[tuple[Product, int]] = []
            for product_id in unique_product_ids:
                product = products_map.get(product_id)
                if not product:
                    raise ProductNotFoundError("Producto no encontrado")
                if product.store_id != store.id:
                    raise InvalidOrderError("Todos los productos deben pertenecer a la misma tienda")
                quantity = qty_by_product[product_id]
                line_total = self._money(product.price * quantity)
                subtotal = self._money(subtotal + line_total)
                normalized_items.append((product, quantity))

            total_amount = self._money(subtotal + delivery_fee_value)
            order_kwargs: dict[str, Any] = {
                "client_id": client_uuid,
                "store_id": store.id,
                "subtotal": subtotal,
                "delivery_fee": delivery_fee_value,
                "total_amount": total_amount,
                "delivery_address": delivery_address.strip() if delivery_address else None,
                "notes": notes.strip() if notes else None,
                "status": "creada",
            }
            if delivery_lat is not None:
                order_kwargs["delivery_lat"] = float(delivery_lat)
            if delivery_lon is not None:
                order_kwargs["delivery_lon"] = float(delivery_lon)
            if delivery_reference:
                order_kwargs["delivery_reference"] = delivery_reference.strip()
            if normalized_method != "pago_movil":
                order_kwargs["payment_method"] = normalized_method

            order = await self.market_repository.create_order(**order_kwargs)
            order_items: list[OrderItem] = []
            for product, quantity in normalized_items:
                created_item = await self.market_repository.create_order_item(
                    order_id=order.id,
                    product_id=product.id,
                    product_name=product.name,
                    unit_price=self._money(product.price),
                    quantity=quantity,
                )
                order_items.append(created_item)

            if normalized_method == "wallet":
                hold_result = await self.wallet_service.process_payment_hold(
                    user_id=client_user_id,
                    amount_usd=total_amount,
                    reason="market_order_hold",
                    reference_id=str(order.id),
                    origin_service="market",
                    auto_commit=False,
                )
            else:
                hold_result = {"hold": None}
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        log_event(
            logger,
            "order.created",
            order_id=str(order.id),
            client_user_id=client_user_id,
            store_id=str(store.id),
            total_amount=float(total_amount),
            item_count=len(order_items),
        )

        return {
            "order": self._serialize_order(
                order,
                order_items=order_items,
                assignment=None,
                store=store,
            ),
            "hold": hold_result["hold"],
        }

    async def accept_order(
        self,
        *,
        order_id: str,
        actor_user_id: str,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid,
                for_update=True,
                include_items=True,
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")
            store = await self.market_repository.get_store_by_id(
                store_id=order.store_id,
                for_update=True,
            )
            if not store:
                raise StoreNotFoundError("Tienda no encontrada")
            if store.owner_id != actor_uuid:
                raise UnauthorizedActionError("Solo el dueño de la tienda puede aceptar la orden")
            if order.status not in ORDER_ACCEPT_ALLOWED_STATUSES:
                raise OrderStateError(
                    f"No se puede aceptar una orden en estado '{order.status}'"
                )

            order = await self.market_repository.update_order_status(
                order=order,
                status="aceptada",
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=None, store=store),
            "transitions": ["aceptada"],
        }

    async def mark_order_preparing(
        self,
        *,
        order_id: str,
        actor_user_id: str,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=True
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")
            store = await self.market_repository.get_store_by_id(store_id=order.store_id)
            if not store or store.owner_id != actor_uuid:
                raise UnauthorizedActionError("Solo el dueño de la tienda puede actualizar la orden")
            if order.status not in {"aceptada", "pagado_comercio"}:
                raise OrderStateError(
                    f"No se puede pasar a preparación una orden en estado '{order.status}'"
                )
            order = await self.market_repository.update_order_status(
                order=order, status="preparando"
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=None, store=store),
            "transitions": ["preparando"],
        }

    async def reject_order(
        self,
        *,
        order_id: str,
        actor_user_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=True
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")
            store = await self.market_repository.get_store_by_id(store_id=order.store_id)
            is_owner = bool(store and store.owner_id == actor_uuid)
            is_client = order.client_id == actor_uuid
            if not is_owner and not is_client:
                raise UnauthorizedActionError("No tienes permiso para cancelar este pedido")
            if order.status not in {"creada", "aceptada"}:
                raise OrderStateError(f"No se puede cancelar un pedido en estado '{order.status}'")
            if reason:
                order.notes = f"{order.notes or ''} | Cancelado: {reason.strip()}".strip(" |")
            order = await self.market_repository.update_order_status(
                order=order, status="cancelada"
            )
            try:
                hold_info = await self.wallet_service.get_active_hold_by_reference(
                    user_id=str(order.client_id),
                    reference_id=order_id,
                    for_update=True,
                )
                if hold_info:
                    await self.wallet_service.release_hold(
                        user_id=str(order.client_id),
                        hold_id=hold_info["hold_id"],
                        auto_commit=False,
                    )
            except Exception:
                pass
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=None, store=store),
            "transitions": ["cancelada"],
        }

    async def report_order_payment(
        self,
        *,
        order_id: str,
        client_user_id: str,
        payment_reference: str,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        client_uuid = self._parse_uuid(client_user_id)
        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=True
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")
            if order.client_id != client_uuid:
                raise UnauthorizedActionError("Solo el cliente del pedido puede reportar el pago")
            if order.status not in {"creada", "aceptada"}:
                raise OrderStateError("El pago ya fue procesado para este pedido")
            order.payment_reference = payment_reference.strip()
            store = await self.market_repository.get_store_by_id(store_id=order.store_id)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        if store:
            try:
                from application.services.notificator_service import NotificatorService  # noqa: PLC0415
                notificator = NotificatorService(session=self.session)
                await notificator.notify(
                    user_id=str(store.owner_id),
                    notification_type="order_payment_reported",
                    title="Pago Móvil reportado",
                    body=f"El cliente reportó la referencia #{order.payment_reference} para el pedido #{order_id[:8]}.",
                    data={"order_id": order_id, "payment_reference": order.payment_reference},
                )
            except Exception:
                pass
        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=None, store=store),
        }

    async def confirm_payment_by_merchant(
        self,
        *,
        order_id: str,
        merchant_user_id: str,
    ) -> dict[str, Any]:
        """
        Flujo P2P — el comercio confirma que recibió el Pago Móvil del cliente.
        Transición: aceptada → pagado_comercio.
        - Libera el hold interno del wallet del cliente (pago ya fue directo P2P).
        - Notifica al cliente por WS que su pedido está en preparación.
        - Dispara el MatchingService para buscar repartidor (BackgroundTask).
        """
        order_uuid = self._parse_uuid(order_id)
        merchant_uuid = self._parse_uuid(merchant_user_id)

        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=True
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")

            store = await self.market_repository.get_store_by_id(
                store_id=order.store_id, for_update=True
            )
            if not store or store.owner_id != merchant_uuid:
                raise UnauthorizedActionError("Solo el dueño de la tienda puede confirmar el pago")

            if order.status not in ORDER_CONFIRM_PAYMENT_STATUSES:
                raise OrderStateError(
                    f"No se puede confirmar pago en estado '{order.status}'"
                )

            order = await self.market_repository.update_order_status(
                order=order, status="pagado_comercio"
            )

            # Liberar hold del wallet del cliente — el pago ya ocurrió P2P
            try:
                hold_info = await self.wallet_service.get_active_hold_by_reference(
                    user_id=str(order.client_id),
                    reference_id=order_id,
                    for_update=True,
                )
                if hold_info:
                    await self.wallet_service.release_hold(
                        user_id=str(order.client_id),
                        hold_id=hold_info["hold_id"],
                        auto_commit=False,
                    )
            except Exception:
                pass  # Si no hay hold, no es error crítico

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        # Notificar al cliente que su pedido está en preparación
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415
            notificator = NotificatorService(session=self.session)
            await notificator.notify(
                user_id=str(order.client_id),
                notification_type="order_payment_confirmed",
                title="¡Pago recibido! 🎉",
                body=f"La tienda confirmó tu pago. Tu pedido #{order_id[:8]} está en preparación.",
                data={"order_id": order_id, "status": "pagado_comercio"},
            )
        except Exception:
            pass

        serialized = self._serialize_order(order, order_items=order.items, assignment=None, store=store)
        return {
            "order": serialized,
            "transitions": ["pagado_comercio"],
            "delivery_lat": float(order.delivery_lat) if hasattr(order, "delivery_lat") and order.delivery_lat else None,
            "delivery_lon": float(order.delivery_lon) if hasattr(order, "delivery_lon") and order.delivery_lon else None,
        }

    async def confirm_delivery_fee_received(
        self,
        *,
        order_id: str,
        driver_user_id: str,
    ) -> dict[str, Any]:
        """
        Flujo P2P — el repartidor confirma que recibió su propina/fee de delivery
        directamente del cliente en la entrega.
        Transición: recogida → entregada (cierre del ciclo P2P).
        Notifica al cliente que su pedido fue completado.
        """
        order_uuid = self._parse_uuid(order_id)
        driver_uuid = self._parse_uuid(driver_user_id)

        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=True
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")

            if order.status not in ORDER_CONFIRM_FEE_STATUSES:
                raise OrderStateError(
                    f"No se puede confirmar entrega en estado '{order.status}'"
                )

            assignment = await self.market_repository.get_delivery_assignment(
                order_id=order.id, driver_id=driver_uuid, for_update=True
            )
            if not assignment:
                raise UnauthorizedActionError("Solo el repartidor asignado puede confirmar la entrega")

            if assignment.status in ASSIGNMENT_TERMINAL_STATUSES:
                raise OrderStateError("La asignación ya fue resuelta")

            assignment = await self.market_repository.update_delivery_assignment_status(
                assignment=assignment, status="entregada"
            )
            order = await self.market_repository.update_order_status(
                order=order, status="entregada"
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        # Notificar al cliente que su pedido fue completado
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415
            notificator = NotificatorService(session=self.session)
            await notificator.notify(
                user_id=str(order.client_id),
                notification_type="order_completed",
                title="Pedido entregado ✓",
                body="Tu pedido fue entregado exitosamente. ¡Gracias por usar Xuve!",
                data={"order_id": order_id, "status": "entregada"},
            )
        except Exception:
            pass

        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=assignment),
            "transitions": ["entregada"],
        }

    async def confirm_receipt_by_client(
        self,
        *,
        order_id: str,
        client_user_id: str,
    ) -> dict[str, Any]:
        """
        El cliente confirma que recibió su pedido.
        Transición: entregada → completada.
        Dispara evento WebSocket 'rating_request' a todas las partes para solicitar valoración.
        """
        order_uuid = self._parse_uuid(order_id)
        client_uuid = self._parse_uuid(client_user_id)

        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=True
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")
            if order.client_id != client_uuid:
                raise UnauthorizedActionError("Solo el cliente puede confirmar la recepción")
            if order.status not in ORDER_CONFIRM_RECEIPT_STATUSES:
                raise OrderStateError(
                    f"No se puede confirmar recepción en estado '{order.status}'"
                )

            assignment = await self.market_repository.get_delivery_assignment(order_id=order.id)
            order = await self.market_repository.update_order_status(order=order, status="completada")
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        # Notificar a todas las partes para que valoren
        await self._fire_rating_request(order=order, assignment=assignment)

        log_event(logger, "order.receipt_confirmed", order_id=order_id, client_user_id=client_user_id)
        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=assignment),
            "message": "Recepción confirmada. ¡Por favor valora tu experiencia!",
        }

    async def _fire_rating_request(self, *, order: Order, assignment: Any) -> None:
        """Envía solicitud de valoración a todas las partes del pedido vía WebSocket."""
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415

            store = await self.market_repository.get_store_by_id(store_id=order.store_id)
            parties: list[str] = [str(order.client_id)]
            if store:
                parties.append(str(store.owner_id))
            if assignment:
                parties.append(str(assignment.driver_id))

            seen: set[str] = set()
            unique_parties = [p for p in parties if not (p in seen or seen.add(p))]  # type: ignore[func-returns-value]

            notificator = NotificatorService(session=self.session)
            await notificator.notify_multi(
                user_ids=unique_parties,
                notification_type="rating_request",
                title="¿Cómo fue tu experiencia?",
                body="Por favor valora tu experiencia con este pedido.",
                data={"order_id": str(order.id), "action": "rate_order"},
            )
        except Exception:
            pass

    async def assign_delivery(
        self,
        *,
        order_id: str,
        driver_user_id: str,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        driver_uuid = self._parse_uuid(driver_user_id)
        now = datetime.now(timezone.utc)
        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid,
                for_update=True,
                include_items=True,
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")
            if order.status not in ORDER_ASSIGN_ALLOWED_STATUSES:
                raise OrderStateError(
                    f"No se puede asignar delivery para una orden en estado '{order.status}'"
                )

            current_assignment = await self.market_repository.get_delivery_assignment(
                order_id=order.id,
                for_update=True,
            )
            if current_assignment and current_assignment.driver_id != driver_uuid:
                if current_assignment.status in {"aceptado", "recogida", "entregada"}:
                    raise OrderStateError("La orden ya está asignada a otro repartidor")

            driver_assignment = await self.market_repository.get_delivery_assignment(
                order_id=order.id,
                driver_id=driver_uuid,
                for_update=True,
            )
            if driver_assignment:
                if driver_assignment.status in ASSIGNMENT_TERMINAL_STATUSES:
                    raise OrderStateError("La asignación ya no está disponible para este pedido")
                assignment = await self.market_repository.update_delivery_assignment_status(
                    assignment=driver_assignment,
                    status="aceptado",
                    responded_at=now,
                )
            else:
                assignment = await self.market_repository.create_delivery_assignment(
                    order_id=order.id,
                    driver_id=driver_uuid,
                    status="aceptado",
                    responded_at=now,
                )
            await self.market_repository.reject_other_delivery_assignments(
                order_id=order.id,
                accepted_driver_id=driver_uuid,
            )

            order = await self.market_repository.update_order_status(order=order, status="recogida")
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        log_event(
            logger,
            "order.delivery_assigned",
            order_id=str(order.id),
            driver_user_id=driver_user_id,
            order_status=order.status,
            assignment_status=assignment.status,
        )

        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=assignment),
            "assignment": self._serialize_assignment(assignment),
        }

    async def complete_delivery(
        self,
        *,
        order_id: str,
        driver_user_id: str,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        driver_uuid = self._parse_uuid(driver_user_id)
        now = datetime.now(timezone.utc)

        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid,
                for_update=True,
                include_items=True,
            )
            if not order:
                raise OrderNotFoundError("Pedido no encontrado")
            if order.status not in ORDER_COMPLETE_ALLOWED_STATUSES:
                raise OrderStateError(
                    f"No se puede completar una orden en estado '{order.status}'"
                )

            assignment = await self.market_repository.get_delivery_assignment(
                order_id=order.id,
                driver_id=driver_uuid,
                for_update=True,
            )
            if not assignment:
                raise UnauthorizedActionError("Solo el repartidor asignado puede entregar la orden")
            if assignment.status in ASSIGNMENT_TERMINAL_STATUSES:
                raise OrderStateError("La asignación ya fue resuelta")

            store = await self.market_repository.get_store_by_id(
                store_id=order.store_id,
                for_update=True,
            )
            if not store:
                raise StoreNotFoundError("Tienda no encontrada")

            hold_capture = await self.wallet_service.capture_hold_by_reference(
                user_id=str(order.client_id),
                reference_id=str(order.id),
                amount_usd=order.total_amount,
                auto_commit=False,
            )

            store_amount = self._money(order.subtotal)
            driver_amount = self._money(order.delivery_fee)

            store_payout = None
            if store_amount > 0:
                store_payout = await self.wallet_service.credit_wallet(
                    user_id=str(store.owner_id),
                    amount_usd=store_amount,
                    entry_type="MARKET_SALE",
                    description=f"Pago pedido {order.id}",
                    reference=str(order.id),
                    auto_commit=False,
                )

            driver_payout = None
            if driver_amount > 0:
                driver_payout = await self.wallet_service.credit_wallet(
                    user_id=str(driver_uuid),
                    amount_usd=driver_amount,
                    entry_type="DELIVERY_EARNING",
                    description=f"Pago delivery pedido {order.id}",
                    reference=str(order.id),
                    auto_commit=False,
                )

            assignment = await self.market_repository.update_delivery_assignment_status(
                assignment=assignment,
                status="entregada",
                responded_at=now,
            )
            order = await self.market_repository.update_order_status(order=order, status="entregada")
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        log_event(
            logger,
            "order.delivered",
            order_id=str(order.id),
            driver_user_id=driver_user_id,
            order_status=order.status,
            assignment_status=assignment.status,
            store_payout_generated=bool(store_payout),
            driver_payout_generated=bool(driver_payout),
        )

        return {
            "order": self._serialize_order(order, order_items=order.items, assignment=assignment),
            "assignment": self._serialize_assignment(assignment),
            "hold_capture": hold_capture,
            "store_payout": store_payout,
            "driver_payout": driver_payout,
        }

    async def _load_stores_and_drivers_maps(
        self,
        *,
        orders: list[Order],
        assignments_by_order: dict[uuid.UUID, DeliveryAssignment],
    ) -> tuple[dict[uuid.UUID, Store], dict[uuid.UUID, IdentityUser]]:
        stores_map: dict[uuid.UUID, Store] = {}
        drivers_map: dict[uuid.UUID, IdentityUser] = {}
        store_ids = list({order.store_id for order in orders if getattr(order, "store_id", None)})
        driver_ids = list(
            {
                a.driver_id
                for a in assignments_by_order.values()
                if a is not None and getattr(a, "driver_id", None)
            }
        )
        try:
            if store_ids:
                res_s = await self.session.execute(select(Store).where(Store.id.in_(store_ids)))
                scalars_s = res_s.scalars()
                if hasattr(scalars_s, "all"):
                    rows_s = scalars_s.all()
                    if isinstance(rows_s, list):
                        stores_map = {s.id: s for s in rows_s if hasattr(s, "id")}
            if driver_ids:
                res_d = await self.session.execute(
                    select(IdentityUser).where(IdentityUser.id.in_(driver_ids))
                )
                scalars_d = res_d.scalars()
                if hasattr(scalars_d, "all"):
                    rows_d = scalars_d.all()
                    if isinstance(rows_d, list):
                        drivers_map = {u.id: u for u in rows_d if hasattr(u, "id")}
        except Exception:
            pass
        return stores_map, drivers_map

    async def list_orders_for_client(
        self,
        *,
        client_user_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        client_uuid = self._parse_uuid(client_user_id)
        orders = await self.market_repository.list_orders_for_client(
            client_id=client_uuid,
            limit=limit,
        )
        assignments_by_order = await self._get_latest_assignments_by_order(orders=orders)
        stores_map, drivers_map = await self._load_stores_and_drivers_maps(
            orders=orders, assignments_by_order=assignments_by_order
        )
        payload: list[dict[str, Any]] = []
        for order in orders:
            assignment = assignments_by_order.get(order.id)
            driver_u = drivers_map.get(assignment.driver_id) if assignment else None
            payload.append(
                self._serialize_order(
                    order,
                    order_items=order.items,
                    assignment=assignment,
                    driver_user=driver_u,
                    store=stores_map.get(order.store_id),
                )
            )
        return payload

    async def list_orders_for_store_owner(
        self,
        *,
        owner_user_id: str,
        statuses: list[str] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        owner_uuid = self._parse_uuid(owner_user_id)
        store = await self.market_repository.get_store_by_owner(owner_id=owner_uuid, active_only=False)
        if not store:
            raise StoreNotFoundError("No tienes una tienda registrada")
        orders = await self.market_repository.list_orders_for_store(
            store_id=store.id,
            statuses=statuses,
            limit=limit,
        )
        assignments_by_order = await self._get_latest_assignments_by_order(orders=orders)
        _, drivers_map = await self._load_stores_and_drivers_maps(
            orders=orders, assignments_by_order=assignments_by_order
        )
        payload: list[dict[str, Any]] = []
        for order in orders:
            assignment = assignments_by_order.get(order.id)
            driver_u = drivers_map.get(assignment.driver_id) if assignment else None
            payload.append(
                self._serialize_order(
                    order,
                    order_items=order.items,
                    assignment=assignment,
                    driver_user=driver_u,
                    store=store,
                )
            )
        return payload

    async def list_active_deliveries_for_driver(
        self, *, driver_user_id: str
    ) -> list[dict[str, Any]]:
        driver_uuid = self._parse_uuid(driver_user_id)
        from sqlalchemy.orm import selectinload as _sil

        stmt = (
            select(Order, DeliveryAssignment)
            .join(DeliveryAssignment, DeliveryAssignment.order_id == Order.id)
            .where(
                DeliveryAssignment.driver_id == driver_uuid,
                DeliveryAssignment.status.in_(("aceptado", "recogida")),
                Order.status.in_(("aceptada", "pagado_comercio", "preparando", "recogida")),
            )
            .options(_sil(Order.items))
            .order_by(Order.created_at.desc())
        )
        rows = (await self.session.execute(stmt)).all()
        orders = [r[0] for r in rows]
        assignments = {r[0].id: r[1] for r in rows}
        stores_map, _ = await self._load_stores_and_drivers_maps(
            orders=orders, assignments_by_order=assignments
        )
        return [
            self._serialize_order(
                order,
                order_items=order.items,
                assignment=assignments.get(order.id),
                store=stores_map.get(order.store_id),
            )
            for order in orders
        ]

    async def list_delivery_history_for_driver(
        self, *, driver_user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        driver_uuid = self._parse_uuid(driver_user_id)
        from sqlalchemy.orm import selectinload as _sil

        stmt = (
            select(Order, DeliveryAssignment)
            .join(DeliveryAssignment, DeliveryAssignment.order_id == Order.id)
            .where(
                DeliveryAssignment.driver_id == driver_uuid,
                DeliveryAssignment.status.in_(("entregada", "cancelada")),
            )
            .options(_sil(Order.items))
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).all()
        orders = [r[0] for r in rows]
        assignments = {r[0].id: r[1] for r in rows}
        stores_map, _ = await self._load_stores_and_drivers_maps(
            orders=orders, assignments_by_order=assignments
        )
        return [
            self._serialize_order(
                order,
                order_items=order.items,
                assignment=assignments.get(order.id),
                store=stores_map.get(order.store_id),
            )
            for order in orders
        ]

    async def get_delivery_driver_stats(self, *, driver_user_id: str) -> dict[str, Any]:
        driver_uuid = self._parse_uuid(driver_user_id)
        today_start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        stmt_today = (
            select(
                func.count(DeliveryAssignment.id),
                func.coalesce(func.sum(Order.delivery_fee), 0),
            )
            .join(Order, Order.id == DeliveryAssignment.order_id)
            .where(
                DeliveryAssignment.driver_id == driver_uuid,
                DeliveryAssignment.status == "entregada",
                DeliveryAssignment.updated_at >= today_start,
            )
        )
        row_today = (await self.session.execute(stmt_today)).one()
        today_deliveries = int(row_today[0] or 0)
        today_earnings = float(row_today[1] or 0.0)

        stmt_total = select(func.count(DeliveryAssignment.id)).where(
            DeliveryAssignment.driver_id == driver_uuid,
            DeliveryAssignment.status == "entregada",
        )
        total_deliveries = int((await self.session.execute(stmt_total)).scalar_one() or 0)
        return {
            "today_deliveries": today_deliveries,
            "today_earnings_usd": round(today_earnings, 2),
            "total_deliveries": total_deliveries,
        }

    async def list_pending_delivery_orders(self, *, limit: int = 50) -> list[dict[str, Any]]:
        orders = await self.market_repository.list_pending_delivery_orders(limit=limit)
        assignments_by_order = await self._get_latest_assignments_by_order(orders=orders)

        client_ids = list({order.client_id for order in orders})
        client_names: dict[uuid.UUID, str] = {}
        if client_ids:
            result = await self.session.execute(
                select(IdentityUser.id, IdentityUser.full_name).where(
                    IdentityUser.id.in_(client_ids)
                )
            )
            client_names = {row[0]: row[1] or "" for row in result.all()}

        payload: list[dict[str, Any]] = []
        for order in orders:
            assignment = assignments_by_order.get(order.id)
            client_full_name = client_names.get(order.client_id, "")
            payload.append(
                self._serialize_pending_order_for_driver(
                    order,
                    order_items=order.items,
                    assignment=assignment,
                    client_full_name=client_full_name,
                )
            )
        return payload

    async def get_order(self, *, order_id: str) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        order = await self.market_repository.get_order_by_id(order_id=order_uuid, include_items=True)
        if not order:
            raise OrderNotFoundError("Pedido no encontrado")
        assignment = await self.market_repository.get_delivery_assignment(order_id=order.id)
        stores_map, drivers_map = await self._load_stores_and_drivers_maps(
            orders=[order],
            assignments_by_order={order.id: assignment} if assignment else {},
        )
        driver_u = drivers_map.get(assignment.driver_id) if assignment else None
        return self._serialize_order(
            order,
            order_items=order.items,
            assignment=assignment,
            driver_user=driver_u,
            store=stores_map.get(order.store_id),
        )

    async def _get_latest_assignments_by_order(
        self,
        *,
        orders: list[Order],
    ) -> dict[uuid.UUID, DeliveryAssignment]:
        order_ids = [order.id for order in orders]
        return await self.market_repository.list_latest_delivery_assignments_for_orders(
            order_ids=order_ids
        )

    @staticmethod
    def _mask_delivery_address(address: str | None) -> str:
        """Devuelve solo la zona general, ocultando la dirección exacta."""
        if not address:
            return "Zona no especificada"
        parts = [p.strip() for p in address.split(",") if p.strip()]
        if len(parts) >= 2:
            return parts[-1]
        raw = parts[0] if parts else address
        return raw[:50] if len(raw) > 50 else raw

    @staticmethod
    def _mask_client_name(full_name: str | None) -> str:
        """Devuelve solo el nombre de pila, ocultando el apellido."""
        if not full_name or not full_name.strip():
            return "Cliente"
        return full_name.strip().split()[0]

    @staticmethod
    def _serialize_pending_order_for_driver(
        order: Order,
        *,
        order_items: list[OrderItem] | None,
        assignment: DeliveryAssignment | None,
        client_full_name: str,
    ) -> dict[str, Any]:
        """Serializa un pedido pendiente con datos del cliente enmascarados (solo nombre de pila y zona)."""
        items_payload: list[dict[str, Any]] = []
        if order_items:
            items_payload = [
                {
                    "product_id": str(item.product_id) if item.product_id else None,
                    "name": item.product_name,
                    "price_usd": float(item.unit_price),
                    "quantity": item.quantity,
                }
                for item in order_items
            ]
        return {
            "order_id": str(order.id),
            "client_first_name": MarketService._mask_client_name(client_full_name),
            "store_id": str(order.store_id),
            "driver_id": str(assignment.driver_id) if assignment else None,
            "assignment_status": assignment.status if assignment else None,
            "items": items_payload,
            "subtotal": float(order.subtotal),
            "delivery_fee": float(order.delivery_fee),
            "total_usd": float(order.total_amount),
            "status": order.status,
            "delivery_zone": MarketService._mask_delivery_address(order.delivery_address),
            "notes": order.notes,
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "updated_at": order.updated_at.isoformat() if order.updated_at else None,
        }

    @staticmethod
    def _serialize_store(
        store: Store,
        *,
        include_payment_details: bool = False,
    ) -> dict[str, Any]:
        """PII-A4: el bloque ``pago_movil`` solo se expone cuando el caller
        confirma que el contexto justifica revelar el teléfono y cédula del
        comercio (p.ej. cliente con pedido activo). En listados públicos y
        respuestas anónimas se omite.
        """
        payload: dict[str, Any] = {
            "store_id": str(store.id),
            "owner_id": str(store.owner_id),
            "name": store.name,
            "description": store.description,
            "category": getattr(store, "category", "general") or "general",
            "address": getattr(store, "address", None),
            "lat": getattr(store, "lat", None),
            "lon": getattr(store, "lon", None),
            "phone": getattr(store, "phone", None),
            "image_url": getattr(store, "image_url", None),
            "is_active": store.is_active,
            "is_open": getattr(store, "is_open", True),
            "rating_avg": float(store.rating_avg) if store.rating_avg is not None else None,
            "total_ratings": store.total_ratings or 0,
            "created_at": store.created_at.isoformat() if store.created_at else None,
            "updated_at": store.updated_at.isoformat() if store.updated_at else None,
        }
        if include_payment_details:
            payload["pago_movil"] = {
                "phone":  getattr(store, "pago_movil_phone",  None),
                "bank":   getattr(store, "pago_movil_bank",   None),
                "cedula": getattr(store, "pago_movil_cedula", None),
            }
        return payload

    @staticmethod
    def _serialize_product(product: Product) -> dict[str, Any]:
        return {
            "product_id": str(product.id),
            "store_id": str(product.store_id),
            "sku": product.sku,
            "name": product.name,
            "description": product.description,
            "category": getattr(product, "category", None),
            "image_url": getattr(product, "image_url", None),
            "stock": getattr(product, "stock", None),
            "price_usd": float(product.price),
            "is_available": product.is_available,
            "created_at": product.created_at.isoformat() if product.created_at else None,
            "updated_at": product.updated_at.isoformat() if product.updated_at else None,
        }

    def _serialize_order(
        self,
        order: Order,
        *,
        order_items: list[OrderItem] | None,
        assignment: DeliveryAssignment | None,
        driver_user: "IdentityUser | None" = None,
        store: "Store | None" = None,
    ) -> dict[str, Any]:
        items_payload: list[dict[str, Any]] = []
        if order_items:
            items_payload = [
                {
                    "product_id": str(item.product_id) if item.product_id else None,
                    "name": item.product_name,
                    "price_usd": float(item.unit_price),
                    "quantity": item.quantity,
                }
                for item in order_items
            ]

        # Datos P2P del repartidor — visibles solo cuando ya está asignado
        driver_pago_movil = None
        if assignment and assignment.status in {"aceptado", "recogida"} and driver_user is not None:
            driver_pago_movil = {
                "phone":  getattr(driver_user, "phone", None),
                "bank":   getattr(driver_user, "pago_movil_bank", None),
                "cedula": getattr(driver_user, "cedula", None),
            }

        # Datos P2P del comercio — visibles siempre para que el cliente pueda pagar
        store_pago_movil = None
        if store is not None:
            store_pago_movil = {
                "phone":  getattr(store, "pago_movil_phone",  None),
                "bank":   getattr(store, "pago_movil_bank",   None),
                "cedula": getattr(store, "pago_movil_cedula", None),
            }

        return {
            "order_id": str(order.id),
            "client_id": str(order.client_id),
            "store_id": str(order.store_id),
            "store_name": getattr(store, "name", None) if store is not None else None,
            "driver_id": str(assignment.driver_id) if assignment else None,
            "assignment_status": assignment.status if assignment else None,
            "items": items_payload,
            "subtotal": float(order.subtotal),
            "delivery_fee": float(order.delivery_fee),
            "total_usd": float(order.total_amount),
            "status": order.status,
            "delivery_address": order.delivery_address,
            "delivery_lat": getattr(order, "delivery_lat", None),
            "delivery_lon": getattr(order, "delivery_lon", None),
            "delivery_reference": getattr(order, "delivery_reference", None),
            "payment_method": getattr(order, "payment_method", "pago_movil") or "pago_movil",
            "payment_reference": getattr(order, "payment_reference", None),
            "notes": order.notes,
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "updated_at": order.updated_at.isoformat() if order.updated_at else None,
            # P2P payment data
            "store_pago_movil": store_pago_movil,
            "driver_pago_movil": driver_pago_movil,
        }

    @staticmethod
    def _serialize_assignment(assignment: DeliveryAssignment) -> dict[str, Any]:
        return {
            "assignment_id": str(assignment.id),
            "order_id": str(assignment.order_id),
            "driver_id": str(assignment.driver_id),
            "status": assignment.status,
            "assigned_at": assignment.assigned_at.isoformat() if assignment.assigned_at else None,
            "responded_at": assignment.responded_at.isoformat() if assignment.responded_at else None,
        }

    @staticmethod
    def _money(value: float | Decimal | int) -> Decimal:
        return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def _parse_uuid(raw_value: str | None) -> uuid.UUID:
        if raw_value is None:
            raise MarketServiceError("Identificador inválido")
        try:
            return uuid.UUID(str(raw_value))
        except (ValueError, TypeError) as exc:
            raise MarketServiceError("Identificador inválido") from exc
