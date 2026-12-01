"""
KYC Routes - Endpoints para solicitudes de verificación
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.kyc_service import (
    InvalidKYCTransitionError,
    InvalidKYCDocumentError,
    KYCRoleAssignmentError,
    KYCRequestAlreadyExistsError,
    KYCRequestNotFoundError,
    KYCService,
    KYCServiceError,
)
from infrastructure.database import get_async_session
from infrastructure.repositories.kyc_repository import KYCRepository
from models.kyc_models import KYCSubmitRequest
from utils.auth import get_current_user, require_kyc_admin_mfa

router = APIRouter(prefix="/kyc", tags=["KYC"])


def get_kyc_service(
    session: AsyncSession = Depends(get_async_session),
) -> KYCService:
    return KYCService(session=session, kyc_repository=KYCRepository(session))


def _map_kyc_exception(exc: Exception) -> None:
    if isinstance(exc, KYCRequestNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(
        exc,
        (
            KYCRequestAlreadyExistsError,
            InvalidKYCTransitionError,
            InvalidKYCDocumentError,
            KYCRoleAssignmentError,
        ),
    ):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, KYCServiceError):
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Error interno de KYC") from exc


@router.post("/submit")
async def submit_kyc_request(
    body: KYCSubmitRequest,
    user: dict = Depends(get_current_user),
    kyc_service: KYCService = Depends(get_kyc_service),
):
    """
    Enviar una nueva solicitud KYC.
    """
    try:
        result = await kyc_service.submit_kyc_request(
            user_id=user["user_id"],
            requested_role=body.requested_role,
            sub_role=body.sub_role,
            payload=body.model_dump(exclude_none=True),
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc
    except Exception as exc:
        _map_kyc_exception(exc)

    return {
        "message": "Solicitud KYC enviada correctamente",
        "kyc_id": result["kyc_id"],
        "status": result["status"],
    }


@router.get("/my-status")
async def get_my_kyc_status(
    user: dict = Depends(get_current_user),
    kyc_service: KYCService = Depends(get_kyc_service),
):
    """Obtener el estado de KYC del usuario actual"""
    try:
        kyc = await kyc_service.get_latest_request_for_user(user_id=user["user_id"])
    except Exception as exc:
        _map_kyc_exception(exc)

    if not kyc:
        return {
            "has_kyc": False,
            "kyc_status": "none",
            "current_role": user.get("role"),
            "pending_role": None,
        }

    pending_role = (
        kyc.get("requested_role")
        if kyc.get("status") in {"pending", "in_review"}
        else None
    )
    return {
        "has_kyc": True,
        "kyc_id": kyc.get("kyc_id"),
        "kyc_status": kyc.get("status"),
        "requested_role": kyc.get("requested_role"),
        "submitted_at": kyc.get("submitted_at"),
        "reviewed_at": kyc.get("reviewed_at"),
        "rejection_reason": kyc.get("rejection_reason"),
        "current_role": user.get("role"),
        "pending_role": pending_role,
    }


@router.get("/roles-info")
async def get_roles_info():
    """Obtener información sobre los roles disponibles para KYC"""
    return {
        "roles": [
            {
                "id": "cliente",
                "label": "Cliente",
                "description": "Verificación de identidad",
                "requirements": ["Foto frontal de cédula", "Selfie de verificación"],
            },
            {
                "id": "conductor",
                "label": "Conductor",
                "description": "Taxi o carro particular",
                "requirements": [
                    "Licencia 2da/3ra",
                    "RCV",
                    "Carnet de Circulación",
                    "Fotos del vehículo",
                ],
            },
            {
                "id": "repartidor",
                "label": "Repartidor",
                "description": "Moto delivery o bicicleta",
                "requirements": ["Licencia 2da/3ra", "RCV", "Fotos del vehículo"],
            },
            {
                "id": "carga_pesada",
                "label": "Carga Pesada",
                "description": "Camiones, cisternas, mudanzas",
                "requirements": [
                    "Licencia 5ta",
                    "Certificado Médico Vial",
                    "RCV Pesado",
                    "Capacidad del vehículo",
                ],
            },
            {
                "id": "chofer_linea",
                "label": "Chofer Interurbano",
                "description": "Chofer de terminal/línea",
                "requirements": [
                    "Licencia 5ta",
                    "Certificado Médico Vial",
                    "RCV Pesado",
                ],
            },
            {
                "id": "medico",
                "label": "Médico",
                "description": "Profesional de la salud",
                "requirements": ["Cédula MPPS", "Título Universitario", "Especialidad"],
            },
            {
                "id": "line_admin",
                "label": "Terminal Admin",
                "description": "Administrador de terminal B2B",
                "requirements": [
                    "RIF Jurídico",
                    "Registro Mercantil",
                    "Permiso de Ruta",
                ],
            },
            {
                "id": "comercio",
                "label": "Comercial",
                "description": "Tienda, restaurante, farmacia",
                "requirements": ["RIF", "Fotos del Local"],
            },
            {
                "id": "rent_owner",
                "label": "Rent Owner",
                "description": "Propietario de vehículo para alquiler",
                "requirements": [
                    "Título de Propiedad",
                    "RCV",
                    "Fotos detalladas del vehículo",
                ],
            },
        ]
    }


@router.post("/admin/approve/{kyc_id}")
async def admin_approve_kyc(
    kyc_id: str,
    user: dict = Depends(require_kyc_admin_mfa),
    kyc_service: KYCService = Depends(get_kyc_service),
):
    """Aprobar solicitud KYC (solo admin con MFA)"""
    try:
        result = await kyc_service.review_kyc_request(
            kyc_request_id=kyc_id,
            reviewer_user_id=user["user_id"],
            decision="approved",
            comments="Aprobado por admin",
        )
    except Exception as exc:
        _map_kyc_exception(exc)

    kyc = result["kyc_request"]
    return {
        "message": "KYC aprobado correctamente",
        "kyc_id": kyc.get("kyc_id"),
        "user_id": kyc.get("user_id"),
        "new_role": result.get("assigned_role"),
        "status": kyc.get("status"),
    }


@router.post("/admin/reject/{kyc_id}")
async def admin_reject_kyc(
    kyc_id: str,
    reason: str = "",
    user: dict = Depends(require_kyc_admin_mfa),
    kyc_service: KYCService = Depends(get_kyc_service),
):
    """Rechazar solicitud KYC (solo admin con MFA)"""
    try:
        result = await kyc_service.review_kyc_request(
            kyc_request_id=kyc_id,
            reviewer_user_id=user["user_id"],
            decision="rejected",
            comments=reason or "Documentación insuficiente",
        )
    except Exception as exc:
        _map_kyc_exception(exc)

    kyc = result["kyc_request"]
    return {
        "message": "KYC rechazado",
        "kyc_id": kyc.get("kyc_id"),
        "user_id": kyc.get("user_id"),
        "reason": kyc.get("rejection_reason"),
        "status": kyc.get("status"),
    }
