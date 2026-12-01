from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.trust_service import (
    DisputeAlreadyExistsError,
    DisputeNotFoundError,
    OrderNotFoundError,
    OrderNotRateableError,
    RatingAlreadyExistsError,
    TrustService,
    TrustServiceError,
    UserNotFoundError,
)
from infrastructure.database import get_async_session
from infrastructure.repositories.market_repository import MarketRepository
from infrastructure.repositories.trust_repository import TrustRepository
from utils.auth import get_current_user, require_admin_mfa
from utils.security_validation import normalize_optional_text, normalize_text

router = APIRouter(prefix="/trust", tags=["Trust"])


# ─────────────────────────────── Schemas ─────────────────────────────────────

class RatingSubmitRequest(BaseModel):
    score: int = Field(..., ge=1, le=5)
    comment: str | None = Field(default=None, max_length=500)

    @field_validator("comment", mode="before")
    @classmethod
    def sanitize_comment(cls, v: str | None) -> str | None:
        return normalize_optional_text(
            v,
            field_name="Comentario",
            max_length=500,
            invalid_chars_message="Comentario contiene caracteres no permitidos",
        )


class DisputeOpenRequest(BaseModel):
    reason: str = Field(..., min_length=10, max_length=1000)

    @field_validator("reason", mode="before")
    @classmethod
    def sanitize_reason(cls, v: str) -> str:
        return normalize_text(
            v,
            field_name="Motivo",
            max_length=1000,
            empty_message="Motivo de disputa requerido",
            invalid_chars_message="Motivo contiene caracteres no permitidos",
        )


class DisputeResolveRequest(BaseModel):
    resolution: str = Field(..., min_length=5, max_length=2000)
    status: str = Field(..., pattern="^(resuelta|cerrada)$")

    @field_validator("resolution", mode="before")
    @classmethod
    def sanitize_resolution(cls, v: str) -> str:
        return normalize_text(
            v,
            field_name="Resolución",
            max_length=2000,
            empty_message="Resolución requerida",
            invalid_chars_message="Resolución contiene caracteres no permitidos",
        )


class StrikeRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)

    @field_validator("reason", mode="before")
    @classmethod
    def sanitize_reason(cls, v: str) -> str:
        return normalize_text(
            v,
            field_name="Motivo",
            max_length=500,
            empty_message="Motivo de strike requerido",
            invalid_chars_message="Motivo contiene caracteres no permitidos",
        )


# ─────────────────────────── Dependency ──────────────────────────────────────

def get_trust_service(session: AsyncSession = Depends(get_async_session)) -> TrustService:
    return TrustService(
        session=session,
        trust_repository=TrustRepository(session=session),
        market_repository=MarketRepository(session=session),
    )


def _is_admin(role: str | None) -> bool:
    return role in {"admin", "admin_ops"}


def _map_trust_exception(exc: Exception) -> None:
    if isinstance(exc, (DisputeNotFoundError, OrderNotFoundError, UserNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, (RatingAlreadyExistsError, DisputeAlreadyExistsError, OrderNotRateableError)):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, TrustServiceError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Error interno de confianza") from exc


# ─────────────────────────────── Endpoints ───────────────────────────────────

@router.post("/orders/{order_id}/rate")
async def submit_rating(
    order_id: str,
    payload: RatingSubmitRequest,
    user: dict = Depends(get_current_user),
    trust_service: TrustService = Depends(get_trust_service),
) -> Any:
    """Submite valoración para un pedido completado. Requiere estado 'completada'."""
    try:
        result = await trust_service.submit_rating(
            order_id=order_id,
            rater_user_id=user["user_id"],
            score=payload.score,
            comment=payload.comment,
        )
    except Exception as exc:
        _map_trust_exception(exc)
    return {"message": "Valoración enviada", "rating": result}


@router.get("/orders/{order_id}/ratings")
async def get_order_ratings(
    order_id: str,
    user: dict = Depends(get_current_user),
    trust_service: TrustService = Depends(get_trust_service),
) -> Any:
    """Devuelve puntajes del pedido.

    BOLA-protegido (S4): solo cliente, dueño de la tienda, conductor asignado
    o admin pueden leer. Cualquier otro usuario recibe 404 para evitar
    enumeración de UUIDs de pedidos. Los comentarios no se exponen aquí.
    """
    try:
        result = await trust_service.get_order_ratings_summary(
            order_id=order_id,
            requester_user_id=user["user_id"],
            requester_role=user.get("role"),
        )
    except Exception as exc:
        _map_trust_exception(exc)
    return result


@router.get("/users/{user_id}/rating")
async def get_user_rating(
    user_id: str,
    user: dict = Depends(get_current_user),
    trust_service: TrustService = Depends(get_trust_service),
) -> Any:
    """Perfil de confianza: promedio y total de valoraciones.

    Acceso restringido a usuarios autenticados para evitar enumeración
    masiva de UUIDs y correlación de PII. La respuesta omite el ``user_id``
    para no facilitar mapeos cruzados desde el cliente.
    """
    _ = user  # solo se exige autenticación; el rating es legible para cualquier usuario logueado
    try:
        result = await trust_service.get_user_rating_summary(user_id=user_id)
    except Exception as exc:
        _map_trust_exception(exc)
    if isinstance(result, dict):
        return {
            "rating_avg": result.get("rating_avg"),
            "total_ratings": result.get("total_ratings"),
        }
    return result


@router.post("/orders/{order_id}/dispute")
async def open_dispute(
    order_id: str,
    payload: DisputeOpenRequest,
    user: dict = Depends(get_current_user),
    trust_service: TrustService = Depends(get_trust_service),
) -> Any:
    """Cliente abre disputa: pagó pero no recibió. Notifica al Admin instantáneamente."""
    try:
        dispute = await trust_service.open_dispute(
            order_id=order_id,
            complainant_user_id=user["user_id"],
            reason=payload.reason,
        )
    except Exception as exc:
        _map_trust_exception(exc)
    return {"message": "Disputa abierta. El equipo de soporte revisará tu caso.", "dispute": dispute}


@router.get("/disputes")
async def list_disputes(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: dict = Depends(get_current_user),
    trust_service: TrustService = Depends(get_trust_service),
) -> Any:
    """Admin: lista todas las disputas activas o filtradas por estado."""
    if not _is_admin(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo administradores pueden ver disputas")
    try:
        disputes = await trust_service.list_disputes(status=status, limit=limit)
    except Exception as exc:
        _map_trust_exception(exc)
    return {"disputes": disputes, "count": len(disputes)}


@router.patch("/disputes/{dispute_id}/resolve")
async def resolve_dispute(
    dispute_id: str,
    payload: DisputeResolveRequest,
    user: dict = Depends(require_admin_mfa),
    trust_service: TrustService = Depends(get_trust_service),
) -> Any:
    """Admin: resuelve o cierra una disputa activa.

    Requiere MFA (header X-MFA-Token) — la dependencia ya valida rol admin.
    """
    try:
        dispute = await trust_service.resolve_dispute(
            dispute_id=dispute_id,
            admin_user_id=user["user_id"],
            resolution=payload.resolution,
            new_status=payload.status,
        )
    except Exception as exc:
        _map_trust_exception(exc)
    return {"message": "Disputa actualizada", "dispute": dispute}


@router.post("/users/{user_id}/strike")
async def issue_strike(
    user_id: str,
    payload: StrikeRequest,
    user: dict = Depends(require_admin_mfa),
    trust_service: TrustService = Depends(get_trust_service),
) -> Any:
    """
    Admin: emite un strike al usuario.
    Si acumula 3 strikes → BANNED automáticamente y sesiones revocadas.

    Requiere MFA (header X-MFA-Token) — la dependencia ya valida rol admin.
    """
    try:
        result = await trust_service.issue_strike(
            target_user_id=user_id,
            reason=payload.reason,
            issued_by_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_trust_exception(exc)
    return result
