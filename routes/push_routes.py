"""Push token registration / deregistration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.push_notification_service import PushNotificationService
from infrastructure.database import get_async_session
from utils.auth import get_current_user
from utils.rate_limiter import get_user_and_ip_rate_limit_key, limiter

router = APIRouter(prefix="/push", tags=["Push Notifications"])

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
