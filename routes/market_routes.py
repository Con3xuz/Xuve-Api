import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.market_service import (
    InvalidOrderError,
    MarketService,
    MarketServiceError,
    OrderNotFoundError,
    OrderStateError,
    ProductNotFoundError,
    StoreNotFoundError,
    UnauthorizedActionError,
)
from application.services.trust_service import (
    DisputeAlreadyExistsError,
    TrustService,
    TrustServiceError,
)
from infrastructure.repositories.trust_repository import TrustRepository
from application.services.wallet_service import (
    HoldNotFoundError,
    HoldStateError,
    InsufficientFundsError,
    InvalidAmountError,
    WalletNotFoundError,
    WalletService,
    WalletServiceError,
)
from infrastructure.database import get_async_session
from infrastructure.repositories.market_repository import MarketRepository
from infrastructure.repositories.wallet_repository import WalletRepository
from models.market_models import CartItem, OrderCreate
from utils.auth import get_current_user
from utils.rate_limiter import limiter

router = APIRouter(prefix="/market", tags=["Market"])
CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")


class DisputeRequest(BaseModel):
    reason: str = Field(..., min_length=10, max_length=1000)

    @field_validator("reason", mode="before")
    @classmethod
    def sanitize_reason(cls, value: str) -> str:
        cleaned = " ".join(str(value).strip().split())
        if not cleaned:
            raise ValueError("Motivo de disputa requerido")
        if CONTROL_CHARS_PATTERN.search(cleaned) or "<" in cleaned or ">" in cleaned:
            raise ValueError("Motivo contiene caracteres no permitidos")
        return cleaned


class StoreCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=150)
    description: str | None = Field(default=None, max_length=500)
    category: str = Field(default="general", max_length=64)
    address: str | None = Field(default=None, max_length=300)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    phone: str | None = Field(default=None, max_length=32)
    image_url: str | None = Field(default=None, max_length=1024)

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: str) -> str:
        normalized = " ".join(str(value).strip().split())
        if not normalized:
            raise ValueError("Nombre de tienda inválido")
        if CONTROL_CHARS_PATTERN.search(normalized):
            raise ValueError("Nombre de tienda contiene caracteres no permitidos")
        if "<" in normalized or ">" in normalized:
            raise ValueError("Nombre de tienda contiene caracteres no permitidos")
        return normalized

    @field_validator("description", "category", "address", "phone", mode="before")
    @classmethod
    def sanitize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(str(value).strip().split())
        if not normalized:
            return None
        if CONTROL_CHARS_PATTERN.search(normalized):
            raise ValueError("Texto contiene caracteres no permitidos")
        if "<" in normalized or ">" in normalized:
            raise ValueError("Texto contiene caracteres no permitidos")
        return normalized


class StoreUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=150)
    description: str | None = Field(default=None, max_length=500)
    category: str | None = Field(default=None, max_length=64)
    address: str | None = Field(default=None, max_length=300)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    phone: str | None = Field(default=None, max_length=32)
    image_url: str | None = Field(default=None, max_length=1024)
    is_open: bool | None = None

    @field_validator("name", "description", "category", "address", "phone", mode="before")
    @classmethod
    def sanitize_opt_fields(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(str(value).strip().split())
        if not normalized:
            return None
        if CONTROL_CHARS_PATTERN.search(normalized) or "<" in normalized or ">" in normalized:
            raise ValueError("Texto contiene caracteres no permitidos")
        return normalized


class StorePagoMovilRequest(BaseModel):
    """Datos P2P del comercio para recibir pagos directos de clientes."""
    pago_movil_phone:  str | None = Field(default=None, max_length=32)
    pago_movil_bank:   str | None = Field(default=None, max_length=80)
    pago_movil_cedula: str | None = Field(default=None, max_length=20)


class ProductCreateRequest(BaseModel):
    store_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=2, max_length=150)
    price_usd: float = Field(..., gt=0)
    sku: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    category: str | None = Field(default=None, max_length=64)
    image_url: str | None = Field(default=None, max_length=1024)
    stock: int | None = Field(default=None, ge=0)
    available: bool = True

    @field_validator("store_id")
    @classmethod
    def validate_store_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("store_id inválido")
        if CONTROL_CHARS_PATTERN.search(normalized):
            raise ValueError("store_id contiene caracteres no permitidos")
        return normalized

    @field_validator("name", mode="before")
    @classmethod
    def validate_product_name(cls, value: str) -> str:
        normalized = " ".join(str(value).strip().split())
        if not normalized:
            raise ValueError("Nombre de producto inválido")
        if CONTROL_CHARS_PATTERN.search(normalized):
            raise ValueError("Nombre de producto contiene caracteres no permitidos")
        if "<" in normalized or ">" in normalized:
            raise ValueError("Nombre de producto contiene caracteres no permitidos")
        return normalized

    @field_validator("sku", "description", "category", mode="before")
    @classmethod
    def sanitize_optional_product_fields(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(str(value).strip().split())
        if not normalized:
            return None
        if CONTROL_CHARS_PATTERN.search(normalized):
            raise ValueError("Texto contiene caracteres no permitidos")
        if "<" in normalized or ">" in normalized:
            raise ValueError("Texto contiene caracteres no permitidos")
        return normalized


class ProductUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=150)
    price_usd: float | None = Field(default=None, gt=0)
    description: str | None = Field(default=None, max_length=500)
    category: str | None = Field(default=None, max_length=64)
    image_url: str | None = Field(default=None, max_length=1024)
    stock: int | None = Field(default=None, ge=0)
    available: bool | None = None

    @field_validator("name", "description", "category", mode="before")
    @classmethod
    def sanitize_opt_product_fields(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(str(value).strip().split())
        if not normalized:
            return None
        if CONTROL_CHARS_PATTERN.search(normalized) or "<" in normalized or ">" in normalized:
            raise ValueError("Texto contiene caracteres no permitidos")
        return normalized


class OrderPaymentReportRequest(BaseModel):
    payment_reference: str = Field(..., min_length=3, max_length=120)

    @field_validator("payment_reference", mode="before")
    @classmethod
    def sanitize_ref(cls, value: str) -> str:
        normalized = " ".join(str(value).strip().split())
        if not normalized or CONTROL_CHARS_PATTERN.search(normalized) or "<" in normalized or ">" in normalized:
            raise ValueError("Referencia de pago inválida")
        return normalized


def get_market_service(
    session: AsyncSession = Depends(get_async_session),
) -> MarketService:
    market_repository = MarketRepository(session=session)
    wallet_service = WalletService(session=session, wallet_repository=WalletRepository(session))
    return MarketService(
        session=session,
        market_repository=market_repository,
        wallet_service=wallet_service,
    )


def get_trust_service(
    session: AsyncSession = Depends(get_async_session),
) -> TrustService:
    return TrustService(
        session=session,
        trust_repository=TrustRepository(session=session),
        market_repository=MarketRepository(session=session),
    )


def _is_admin_role(role: str | None) -> bool:
    return role in {"admin", "admin_ops"}


def _is_store_role(role: str | None) -> bool:
    return role in {"comercio"} or _is_admin_role(role)


def _is_delivery_role(role: str | None) -> bool:
    return role in {"repartidor"} or _is_admin_role(role)


def _to_order_items(items: list[CartItem]) -> list[dict[str, Any]]:
    return [{"product_id": item.product_id, "quantity": item.quantity} for item in items]

def _map_market_exception(exc: Exception) -> None:
    if isinstance(
        exc,
        (
            StoreNotFoundError,
            ProductNotFoundError,
            OrderNotFoundError,
            HoldNotFoundError,
            WalletNotFoundError,
        ),
    ):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, UnauthorizedActionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(
        exc,
        (
            InvalidOrderError,
            OrderStateError,
            InvalidAmountError,
            InsufficientFundsError,
            HoldStateError,
        ),
    ):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, (MarketServiceError, WalletServiceError)):
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Error interno de Market") from exc


@router.get("/stores")
async def get_market_stores(
    limit: int = Query(default=100, ge=1, le=200),
    market_service: MarketService = Depends(get_market_service),
):
    return await market_service.list_stores(active_only=True, limit=limit)


@router.get("/my-store")
async def get_my_store(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_store_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo comercios pueden consultar su tienda")
    try:
        store = await market_service.get_my_store(owner_user_id=user["user_id"])
    except Exception as exc:
        _map_market_exception(exc)
    return {"store": store}


@router.post("/stores")
async def create_store(
    payload: StoreCreateRequest,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_store_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo comercios pueden crear tiendas")
    try:
        store = await market_service.create_store(
            owner_user_id=user["user_id"],
            name=payload.name,
            description=payload.description,
            category=payload.category or "general",
            address=payload.address,
            lat=payload.lat,
            lon=payload.lng,
            phone=payload.phone,
            image_url=payload.image_url,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"message": "Tienda creada", "store": store}


@router.patch("/stores/{store_id}")
async def update_store(
    store_id: str,
    payload: StoreUpdateRequest,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_store_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo comercios pueden editar tiendas")
    try:
        store = await market_service.update_store(
            store_id=store_id,
            owner_user_id=user["user_id"],
            name=payload.name,
            description=payload.description,
            category=payload.category,
            address=payload.address,
            lat=payload.lat,
            lon=payload.lng,
            phone=payload.phone,
            image_url=payload.image_url,
            is_open=payload.is_open,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"message": "Tienda actualizada", "store": store}


@router.patch("/stores/{store_id}/pago-movil")
async def update_store_pago_movil(
    store_id: str,
    payload: StorePagoMovilRequest,
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
):
    """
    El comercio configura sus datos de Pago Móvil para recibir pagos P2P del cliente.
    Solo el dueño de la tienda puede actualizar estos datos.
    """
    if not _is_store_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo comercios pueden configurar Pago Móvil")
    from sqlalchemy import select  # noqa: PLC0415
    from infrastructure.models.market import Store  # noqa: PLC0415
    import uuid  # noqa: PLC0415
    try:
        store_uuid = uuid.UUID(store_id)
        result = await session.execute(
            select(Store).where(Store.id == store_uuid).with_for_update()
        )
        store = result.scalar_one_or_none()
        if not store:
            raise HTTPException(status_code=404, detail="Tienda no encontrada")
        if str(store.owner_id) != user["user_id"]:
            raise HTTPException(status_code=403, detail="Solo el dueño puede editar la tienda")
        store.pago_movil_phone  = payload.pago_movil_phone
        store.pago_movil_bank  = payload.pago_movil_bank
        store.pago_movil_cedula = payload.pago_movil_cedula
        await session.commit()
    except HTTPException:
        raise
    except Exception as exc:
        await session.rollback()
        raise HTTPException(status_code=500, detail="Error al actualizar datos de Pago Móvil") from exc
    return {
        "message": "Datos de Pago Móvil actualizados",
        "pago_movil": {
            "phone":  payload.pago_movil_phone,
            "bank":   payload.pago_movil_bank,
            "cedula": payload.pago_movil_cedula,
        },
    }


@router.get("/stores/{store_id}")
async def get_store(
    store_id: str,
    market_service: MarketService = Depends(get_market_service),
):
    try:
        return await market_service.get_store(store_id=store_id)
    except Exception as exc:
        _map_market_exception(exc)


@router.get("/stores/{store_id}/products")
async def get_store_products(
    store_id: str,
    market_service: MarketService = Depends(get_market_service),
):
    try:
        products = await market_service.list_store_products(
            store_id=store_id,
            only_available=True,
            limit=200,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return products


@router.get("/products")
async def get_all_products(
    store_id: str | None = None,
    market_service: MarketService = Depends(get_market_service),
):
    try:
        products = await market_service.list_products(
            store_id=store_id,
            only_available=True,
            limit=200,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return products


@router.get("/stores/{store_id}/catalog")
async def get_store_owner_catalog(
    store_id: str,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    """Lista todo el catálogo de la tienda (incluyendo productos agotados/ocultos) para su dueño."""
    if not _is_store_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo comercios pueden ver el catálogo completo")
    try:
        products = await market_service.list_store_products(
            store_id=store_id,
            only_available=False,
            limit=200,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return products


@router.post("/products")
async def create_product(
    payload: ProductCreateRequest,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_store_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo comercios pueden crear productos")
    try:
        product = await market_service.create_product(
            owner_user_id=user["user_id"],
            store_id=payload.store_id,
            name=payload.name,
            price_usd=payload.price_usd,
            sku=payload.sku,
            description=payload.description,
            category=payload.category,
            image_url=payload.image_url,
            stock=payload.stock,
            is_available=payload.available,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"message": "Producto creado", "product": product}


@router.patch("/products/{product_id}")
async def update_product(
    product_id: str,
    payload: ProductUpdateRequest,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_store_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo comercios pueden editar productos")
    try:
        product = await market_service.update_product(
            product_id=product_id,
            owner_user_id=user["user_id"],
            name=payload.name,
            price_usd=payload.price_usd,
            description=payload.description,
            category=payload.category,
            image_url=payload.image_url,
            stock=payload.stock,
            is_available=payload.available,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"message": "Producto actualizado", "product": product}


@limiter.limit("15/minute")
@router.post("/orders")
async def create_order(
    request: Request,
    order: OrderCreate,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    _ = request
    try:
        result = await market_service.create_order(
            client_user_id=user["user_id"],
            store_id=order.store_id,
            items=_to_order_items(order.items),
            delivery_address=order.delivery_address,
            delivery_lat=order.delivery_lat,
            delivery_lon=order.delivery_lng,
            delivery_reference=order.delivery_reference,
            payment_method=order.payment_method,
            delivery_fee=1.50,
            notes=order.notes,
        )
    except Exception as exc:
        _map_market_exception(exc)
    payload = result["order"]
    payload["delivery_lat"] = order.delivery_lat
    payload["delivery_lng"] = order.delivery_lng
    payload["hold"] = result["hold"]
    return payload


@router.post("/orders/{order_id}/report-payment")
async def report_order_payment(
    order_id: str,
    payload: OrderPaymentReportRequest,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    try:
        result = await market_service.report_order_payment(
            order_id=order_id,
            client_user_id=user["user_id"],
            payment_reference=payload.payment_reference,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {
        "message": "Referencia de pago reportada al comercio",
        "order": result["order"],
    }


@router.get("/orders")
async def get_user_orders(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    try:
        orders = await market_service.list_orders_for_client(
            client_user_id=user["user_id"],
            limit=100,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return orders


@router.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    try:
        order = await market_service.get_order(order_id=order_id)
    except Exception as exc:
        _map_market_exception(exc)

    if _is_admin_role(user.get("role")):
        return order
    if order["client_id"] == user["user_id"]:
        return order
    if order.get("driver_id") == user["user_id"]:
        return order
    if _is_store_role(user.get("role")):
        try:
            store = await market_service.get_store(store_id=order["store_id"])
            if store["owner_id"] == user["user_id"]:
                return order
        except Exception as exc:
            _map_market_exception(exc)

    raise HTTPException(status_code=403, detail="No tienes acceso a este pedido")


@router.get("/delivery/pending")
async def get_pending_deliveries(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_delivery_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo repartidores pueden ver pedidos pendientes")
    try:
        deliveries = await market_service.list_pending_delivery_orders(limit=50)
    except Exception as exc:
        _map_market_exception(exc)
    return {"deliveries": deliveries}


@router.get("/delivery/active")
async def get_active_deliveries(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_delivery_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo repartidores pueden ver entregas activas")
    try:
        deliveries = await market_service.list_active_deliveries_for_driver(
            driver_user_id=user["user_id"]
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"deliveries": deliveries}


@router.get("/delivery/history")
async def get_delivery_history(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_delivery_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo repartidores pueden ver su historial")
    try:
        deliveries = await market_service.list_delivery_history_for_driver(
            driver_user_id=user["user_id"]
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"deliveries": deliveries}


@router.get("/delivery/stats")
async def get_delivery_stats(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_delivery_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo repartidores pueden ver estadísticas")
    try:
        return await market_service.get_delivery_driver_stats(driver_user_id=user["user_id"])
    except Exception as exc:
        _map_market_exception(exc)


@router.post("/delivery/{order_id}/accept")
async def accept_delivery(
    order_id: str,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_delivery_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo repartidores pueden tomar pedidos")
    try:
        result = await market_service.assign_delivery(
            order_id=order_id,
            driver_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_market_exception(exc)
    response_payload = {
        "message": "Pedido tomado por repartidor",
        "order": result["order"],
        "assignment": result["assignment"],
    }
    return response_payload


@router.post("/delivery/{order_id}/confirm-fee-received")
async def confirm_delivery_fee(
    order_id: str,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    """
    Flujo P2P — el repartidor confirma que recibió su fee directamente del cliente
    al momento de la entrega (Pago Móvil o efectivo).
    Cierra el ciclo: recogida → entregada.
    """
    if not _is_delivery_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo repartidores pueden confirmar la entrega")
    try:
        result = await market_service.confirm_delivery_fee_received(
            order_id=order_id,
            driver_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {
        "message": "Entrega y pago confirmados. Ciclo completado.",
        "order": result["order"],
    }


@router.post("/orders/{order_id}/complete")
async def complete_order(
    order_id: str,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_delivery_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo repartidores pueden entregar pedidos")
    try:
        result = await market_service.complete_delivery(
            order_id=order_id,
            driver_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_market_exception(exc)
    response_payload = {
        "message": "Pedido entregado",
        "order": result["order"],
        "assignment": result["assignment"],
        "hold_capture": result["hold_capture"],
        "store_payout": result["store_payout"],
        "driver_payout": result["driver_payout"],
    }
    return response_payload


@router.post("/orders/{order_id}/confirm-receipt")
async def confirm_receipt(
    order_id: str,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    """
    El cliente confirma la recepción del pedido.
    Transición: entregada → completada.
    Dispara solicitud de valoración mútua a todas las partes vía WebSocket.
    """
    try:
        result = await market_service.confirm_receipt_by_client(
            order_id=order_id,
            client_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_market_exception(exc)
    return result


@router.post("/orders/{order_id}/dispute")
async def open_dispute(
    order_id: str,
    payload: DisputeRequest,
    user: dict = Depends(get_current_user),
    trust_service: TrustService = Depends(get_trust_service),
):
    """
    El cliente abre una disputa: pagó pero no recibió el pedido.
    Transición de orden: estado_actual → en_disputa.
    Notifica al Admin instantáneamente vía WebSocket y notificación persistida.
    """
    try:
        dispute = await trust_service.open_dispute(
            order_id=order_id,
            complainant_user_id=user["user_id"],
            reason=payload.reason,
        )
    except DisputeAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TrustServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Error al abrir disputa") from exc
    return {
        "message": "Disputa abierta. El equipo de soporte revisará tu caso.",
        "dispute": dispute,
    }
