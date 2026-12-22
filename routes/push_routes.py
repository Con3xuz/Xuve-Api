"""Push token registration / deregistration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, field_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.push_notification_service import PushNotificationService
from infrastructure.database import get_async_session
from infrastructure.models.communication import Notification
from utils.auth import get_current_user
from utils.rate_limiter import get_user_and_ip_rate_limit_key, limiter

router = APIRouter(prefix="/push", tags=["Push Notifications"])
notifications_router = APIRouter(prefix="/notifications", tags=["Notifications"])

VALID_PLATFORMS = {"ios", "android", "web"}


class RegisterTokenRequest(BaseModel):
    token: str
    platform: str

    @field_validator("platform")
    @classmethod
    def platform_must_be_valid(cls, v: str) -> str:
        if v not in VALID_PLATFORMS:
            raise ValueError(f"platform must be one of {VALID_PLATFORMS}")
        return v

    @field_validator("token")
    @classmethod
    def token_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("token cannot be empty")
        return v.strip()


class DeregisterTokenRequest(BaseModel):
    token: str


@limiter.limit("10/minute", key_func=get_user_and_ip_rate_limit_key)
@router.post("/token")
async def register_push_token(
    request: Request,
    body: RegisterTokenRequest,
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """Store or reassign a device FCM token for the authenticated user."""
    svc = PushNotificationService(session=session)
    await svc.register_token(
        user_id=user["user_id"],
        token=body.token,
        platform=body.platform,
    )
    return {"message": "Token registrado"}


@limiter.limit("10/minute", key_func=get_user_and_ip_rate_limit_key)
@router.delete("/token")
async def deregister_push_token(
    request: Request,
    body: DeregisterTokenRequest,
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """Mark a device token as inactive (on logout or device change).

    S4-A2: la desactivación valida en BD que el ``user_id`` autenticado sea
    el dueño del token. Cualquier otro caso devuelve 404 sin filtrar si el
    token existe para otro usuario (anti-enumeración).
    """
    svc = PushNotificationService(session=session)
    try:
        await svc.deregister_token(token=body.token, user_id=user["user_id"])
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Token no encontrado") from exc
    return {"message": "Token eliminado"}


@notifications_router.get("")
async def list_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    unread_only: bool = Query(default=False),
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    import uuid  # noqa: PLC0415

    user_uuid = uuid.UUID(str(user["user_id"]))
    stmt = select(Notification).where(Notification.user_id == user_uuid)
    if unread_only:
        stmt = stmt.where(Notification.status == "unread")
    stmt = stmt.order_by(Notification.created_at.desc()).limit(limit)
    rows = list((await session.execute(stmt)).scalars().all())
    items = [
        {
            "notification_id": str(n.id),
            "type": n.notification_type,
            "title": n.title,
            "body": n.body,
            "status": n.status,
            "read_at": n.read_at.isoformat() if n.read_at else None,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        }
        for n in rows
    ]
    unread_count = sum(1 for n in rows if n.status == "unread")
    return {"notifications": items, "unread_count": unread_count}


@notifications_router.post("/{notification_id}/read")
async def mark_notification_read(
    notification_id: str,
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    import uuid  # noqa: PLC0415
    from datetime import datetime, timezone  # noqa: PLC0415

    user_uuid = uuid.UUID(str(user["user_id"]))
    try:
        notif_uuid = uuid.UUID(notification_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="ID inválido") from exc

    stmt = select(Notification).where(
        Notification.id == notif_uuid,
        Notification.user_id == user_uuid,
    )
    notif = (await session.execute(stmt)).scalar_one_or_none()
    if not notif:
        raise HTTPException(status_code=404, detail="Notificación no encontrada")
    notif.status = "read"
    notif.read_at = datetime.now(timezone.utc)
    await session.commit()
    return {"message": "Notificación leída"}


@notifications_router.post("/read-all")
async def mark_all_notifications_read(
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    import uuid  # noqa: PLC0415
    from datetime import datetime, timezone  # noqa: PLC0415

    user_uuid = uuid.UUID(str(user["user_id"]))
    now = datetime.now(timezone.utc)
    await session.execute(
        update(Notification)
        .where(Notification.user_id == user_uuid, Notification.status == "unread")
        .values(status="read", read_at=now)
    )
    await session.commit()
    return {"message": "Todas las notificaciones marcadas como leídas"}
