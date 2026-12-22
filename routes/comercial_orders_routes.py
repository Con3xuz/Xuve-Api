from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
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
from infrastructure.database import get_async_session
from infrastructure.repositories.market_repository import MarketRepository
from infrastructure.repositories.wallet_repository import WalletRepository
from application.services.wallet_service import WalletService
from utils.auth import get_current_user

router = APIRouter(prefix="/comercial/orders", tags=["Comercial Orders"])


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


def _is_commerce_role(role: str | None) -> bool:
    return role in {"comercio", "admin", "admin_ops"}


def _map_market_exception(exc: Exception) -> None:
    if isinstance(exc, (StoreNotFoundError, ProductNotFoundError, OrderNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, UnauthorizedActionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, (InvalidOrderError, OrderStateError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, MarketServiceError):
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Error interno de pedidos comerciales") from exc


@router.get("/incoming")
async def get_incoming_orders(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")
    try:
        orders = await market_service.list_orders_for_store_owner(
            owner_user_id=user["user_id"],
            statuses=["creada"],
            limit=100,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"orders": orders, "count": len(orders)}


@router.get("/active")
async def get_active_orders(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")
    try:
        orders = await market_service.list_orders_for_store_owner(
            owner_user_id=user["user_id"],
            statuses=["aceptada", "pagado_comercio", "preparando", "recogida"],
            limit=100,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"orders": orders, "count": len(orders)}


@router.get("/history")
async def get_order_history(
    limit: int = Query(default=20, ge=1, le=200),
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")
    try:
        orders = await market_service.list_orders_for_store_owner(
            owner_user_id=user["user_id"],
            statuses=["entregada", "completada", "en_disputa", "cancelada"],
            limit=limit,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {"orders": orders}


@router.post("/{order_id}/accept")
async def accept_order(
    order_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")
    try:
        result = await market_service.accept_order(
            order_id=order_id,
            actor_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_market_exception(exc)

    # Trigger matching engine after the response is sent
    order = result["order"]
    delivery_lat = order.get("delivery_lat") or 0.0
    delivery_lon = order.get("delivery_lon") or 0.0
    if delivery_lat and delivery_lon:
        background_tasks.add_task(
            _run_delivery_matching,
            order_id=order_id,
            order_lat=float(delivery_lat),
            order_lon=float(delivery_lon),
        )

    return {
        "message": "Pedido aceptado",
        "order_id": order_id,
        "new_status": result["order"]["status"],
        "order": result["order"],
        "transitions": result["transitions"],
    }


async def _run_delivery_matching(
    *, order_id: str, order_lat: float, order_lon: float
) -> None:
    """Runs in background — creates its own DB session."""
    import logging  # noqa: PLC0415
    from infrastructure.database import AsyncSessionLocal  # noqa: PLC0415
    from application.services.matching_service import MatchingService  # noqa: PLC0415

    _log = logging.getLogger(__name__)
    try:
        async with AsyncSessionLocal() as session:
            svc = MatchingService(session=session)
            await svc.match_delivery_order(
                order_id=order_id,
                order_lat=order_lat,
                order_lon=order_lon,
            )
    except Exception as exc:
        _log.error("matching.background_task_failed order_id=%s error=%s", order_id, exc)


@router.post("/{order_id}/confirm-payment")
async def confirm_payment(
    order_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    """
    Flujo P2P — el comercio confirma que recibió el Pago Móvil del cliente.
    Cambia la orden a 'pagado_comercio' y dispara el matching de repartidor.
    """
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")
    try:
        result = await market_service.confirm_payment_by_merchant(
            order_id=order_id,
            merchant_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_market_exception(exc)

    # Disparar matching ahora que el pago fue confirmado
    delivery_lat = result.get("delivery_lat") or 0.0
    delivery_lon = result.get("delivery_lon") or 0.0
    if delivery_lat and delivery_lon:
        background_tasks.add_task(
            _run_delivery_matching,
            order_id=order_id,
            order_lat=float(delivery_lat),
            order_lon=float(delivery_lon),
        )

    return {
        "message": "Pago confirmado. Buscando repartidor...",
        "order_id": order_id,
        "new_status": result["order"]["status"],
        "order": result["order"],
    }


@router.post("/{order_id}/preparing")
async def mark_preparing(
    order_id: str,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")
    try:
        result = await market_service.mark_order_preparing(
            order_id=order_id,
            actor_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {
        "message": "Pedido en preparación",
        "order_id": order_id,
        "new_status": result["order"]["status"],
        "order": result["order"],
    }


@router.post("/{order_id}/reject")
async def reject_store_order(
    order_id: str,
    reason: str | None = None,
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")
    try:
        result = await market_service.reject_order(
            order_id=order_id,
            actor_user_id=user["user_id"],
            reason=reason,
        )
    except Exception as exc:
        _map_market_exception(exc)
    return {
        "message": "Pedido cancelado",
        "order_id": order_id,
        "new_status": result["order"]["status"],
        "order": result["order"],
    }


@router.get("/stats/today")
async def get_today_stats(
    user: dict = Depends(get_current_user),
    market_service: MarketService = Depends(get_market_service),
):
    if not _is_commerce_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Acceso denegado")

    today = datetime.now(timezone.utc).date()
    try:
        orders = await market_service.list_orders_for_store_owner(
            owner_user_id=user["user_id"],
            statuses=None,
            limit=500,
        )
    except Exception as exc:
        _map_market_exception(exc)

    today_orders = []
    for order in orders:
        created_at = order.get("created_at")
        if not created_at:
            continue
        try:
            dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            if dt.date() == today:
                today_orders.append(order)
        except ValueError:
            continue

    completed_statuses = {"entregada", "completada"}
    stats = {
        "pending": len([o for o in today_orders if o.get("status") == "creada"]),
        "preparing": len(
            [o for o in today_orders if o.get("status") in {"aceptada", "pagado_comercio", "preparando", "recogida"}]
        ),
        "completed": len([o for o in today_orders if o.get("status") in completed_statuses]),
        "cancelled": len([o for o in today_orders if o.get("status") == "cancelada"]),
        "total_orders": len(today_orders),
        "total_revenue": float(
            sum((float(o.get("subtotal", 0.0)) for o in today_orders if o.get("status") in completed_statuses))
        ),
    }
    return stats
