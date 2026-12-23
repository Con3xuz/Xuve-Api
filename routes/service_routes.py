from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from application.services.geo_service import GeoService

from application.services.mobility_service import (
    AuthorizationError,
    CoverageValidationError,
    InvalidServiceRequestError,
    InvalidStateTransitionError,
    MobilityService,
    MobilityServiceError,
    PendingRatingRequiredError,
    ServiceDisputeNotFoundError,
    ServiceNotFoundError,
)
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
from infrastructure.repositories.mobility_repository import (
    DuplicateServiceDisputeError,
    IllegalServiceTransitionError,
    MobilityRepository,
)
from infrastructure.repositories.wallet_repository import WalletRepository
from models.service_models import ServiceRequest
from utils.auth import get_current_user, require_admin_mfa, require_subscription
from utils.rate_limiter import limiter

router = APIRouter(prefix="/services", tags=["Services"])


def get_mobility_service(
    session: AsyncSession = Depends(get_async_session),
) -> MobilityService:
    mobility_repository = MobilityRepository(session=session)
    wallet_service = WalletService(session=session, wallet_repository=WalletRepository(session))
    return MobilityService(
        session=session,
        mobility_repository=mobility_repository,
        wallet_service=wallet_service,
        geo_service=GeoService(),
    )


def _is_driver_role(role: str | None) -> bool:
    return role in {"conductor"}


def _is_provider_availability_role(role: str | None) -> bool:
    return role in {"conductor", "repartidor"}


def _is_admin_role(role: str | None) -> bool:
    return role in {"admin", "admin_ops"}


def _map_service_exception(exc: Exception) -> None:
    if isinstance(exc, (ServiceNotFoundError, WalletNotFoundError, HoldNotFoundError, ServiceDisputeNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, AuthorizationError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, InvalidServiceRequestError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, PendingRatingRequiredError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, CoverageValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, DuplicateServiceDisputeError):
        # M-A3: race condition resuelta por el UNIQUE constraint
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(
        exc,
        (
            InvalidStateTransitionError,
            IllegalServiceTransitionError,  # M-A2: CAS atómico de estado
            InvalidAmountError,
            InsufficientFundsError,
            HoldStateError,
        ),
    ):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, (MobilityServiceError, WalletServiceError)):
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Error interno de movilidad") from exc


# ──────────────────────────────── SOLICITUD ──────────────────────────────────

@limiter.limit("8/minute")
@router.post("/request")
async def request_service(
    request: Request,
    service_req: ServiceRequest,
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    _ = request
    if (
        service_req.pickup_lat is None
        or service_req.pickup_lng is None
        or service_req.dropoff_lat is None
        or service_req.dropoff_lng is None
    ):
        raise HTTPException(status_code=400, detail="Ubicación de origen/destino requerida")
    pickup_reference = (service_req.pickup_reference or "").strip()
    dropoff_reference = service_req.dropoff_reference.strip() if service_req.dropoff_reference else None
    if len(pickup_reference) < 4:
        raise HTTPException(
            status_code=422,
            detail="Debes indicar una referencia válida para el punto de recogida",
        )
    if not service_req.pickup_pin_confirmed:
        raise HTTPException(
            status_code=422,
            detail="Debes confirmar el pin del punto de recogida antes de solicitar el servicio",
        )
    # F-A1: ``estimated_fare`` ya no es obligatorio ni autoritativo — el
    # backend recalcula la tarifa server-side (distancia + tarifa base) y
    # crea el hold contra ese valor. El cliente puede enviarlo como hint
    # advisorio, pero no se confía en él.

    try:
        result = await mobility_service.request_service(
            client_user_id=user["user_id"],
            pickup_lat=service_req.pickup_lat,
            pickup_lng=service_req.pickup_lng,
            dropoff_lat=service_req.dropoff_lat,
            dropoff_lng=service_req.dropoff_lng,
            estimated_fare=service_req.estimated_fare,
            payment_method=service_req.payment_method,
            pickup_address=service_req.pickup_address,
            dropoff_address=service_req.dropoff_address,
            pickup_place_id=service_req.pickup_place_id,
            dropoff_place_id=service_req.dropoff_place_id,
            pickup_reference=pickup_reference,
            dropoff_reference=dropoff_reference,
            coverage_zone_id=service_req.coverage_zone_id,
            route_distance_meters=service_req.route_distance_meters,
            route_duration_seconds=service_req.route_duration_seconds,
            route_provider=service_req.route_provider,
            pickup_pin_confirmed=service_req.pickup_pin_confirmed,
            dropoff_pin_confirmed=service_req.dropoff_pin_confirmed,
        )
    except Exception as exc:
        _map_service_exception(exc)

    payload = dict(result["service"])
    payload.update(
        {
            "service_type": service_req.service_type,
            "vehicle_preference": service_req.vehicle_preference,
            "payment_method": service_req.payment_method or "wallet",
            "route_id": service_req.route_id,
            "notes": service_req.notes,
            "hold": result["hold"],
            "assignments": result["assignments"],
        }
    )
    return payload


# ─────────────────────────────── LISTADOS ────────────────────────────────────

@router.get("/active")
async def get_active_services(
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    try:
        if _is_driver_role(user.get("role")):
            services = await mobility_service.list_active_services_for_driver(
                driver_user_id=user["user_id"]
            )
        else:
            services = await mobility_service.list_active_services_for_client(
                client_user_id=user["user_id"]
            )
    except Exception as exc:
        _map_service_exception(exc)
    return services


@router.get("/driver/active")
async def get_driver_active_services(
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    role = user.get("role")
    if not _is_driver_role(role) and not _is_admin_role(role):
        raise HTTPException(status_code=403, detail="Solo conductores pueden ver viajes activos")
    try:
        services = await mobility_service.list_active_services_for_driver(
            driver_user_id=user["user_id"]
        )
    except Exception as exc:
        _map_service_exception(exc)
    return services


@router.get("/driver/history")
async def get_driver_service_history(
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    role = user.get("role")
    if not _is_driver_role(role) and not _is_admin_role(role):
        raise HTTPException(status_code=403, detail="Solo conductores pueden ver su historial")
    try:
        services = await mobility_service.list_service_history_for_driver(
            driver_user_id=user["user_id"]
        )
    except Exception as exc:
        _map_service_exception(exc)
    return services


@router.get("/driver/stats")
async def get_driver_stats(
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    role = user.get("role")
    if not _is_driver_role(role) and not _is_admin_role(role):
        raise HTTPException(status_code=403, detail="Solo conductores pueden ver estadísticas")
    try:
        return await mobility_service.get_driver_stats(driver_user_id=user["user_id"])
    except Exception as exc:
        _map_service_exception(exc)


@router.get("/driver/pending")
async def get_driver_pending_services(
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    role = user.get("role")
    if not _is_driver_role(role) and not _is_admin_role(role):
        raise HTTPException(status_code=403, detail="Solo conductores pueden ver pendientes")
    try:
        services = await mobility_service.list_pending_services_for_driver(
            driver_user_id=user["user_id"]
        )
    except Exception as exc:
        _map_service_exception(exc)
    return services


@router.get("/history")
async def get_service_history(
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    try:
        if _is_driver_role(user.get("role")):
            services = await mobility_service.list_service_history_for_driver(
                driver_user_id=user["user_id"]
            )
        else:
            services = await mobility_service.list_service_history_for_client(
                client_user_id=user["user_id"]
            )
    except Exception as exc:
        _map_service_exception(exc)
    return services


@router.get("/disputes")
async def list_service_disputes(
    status: str | None = None,
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    if not _is_admin_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo admins pueden listar disputas")
    try:
        disputes = await mobility_service.list_service_disputes(status=status)
    except Exception as exc:
        _map_service_exception(exc)
    return disputes


# ────────────────────────── CICLO DE VIDA DEL SERVICIO ───────────────────────

@router.post("/{service_id}/accept")
async def accept_service(
    service_id: str,
    user: dict = Depends(require_subscription),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    if not _is_driver_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo conductores pueden aceptar servicios")
    try:
        result = await mobility_service.accept_assignment(
            service_id=service_id,
            driver_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Servicio aceptado",
        "service": result["service"],
        "assignment": result["assignment"],
    }


@router.post("/{service_id}/start")
async def start_service(
    service_id: str,
    user: dict = Depends(require_subscription),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Conductor marca 'Llegué al punto de recogida' → estado conductor_llego.

    El cliente debe confirmar el abordaje vía /confirm-arrival para iniciar el viaje.
    """
    if not _is_driver_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo conductores pueden marcar llegada")
    try:
        result = await mobility_service.start_service(
            service_id=service_id,
            driver_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Llegada al punto de recogida confirmada. Esperando abordaje del cliente.",
        "service": result["service"],
    }


@router.post("/{service_id}/confirm-arrival")
async def confirm_passenger_boarded(
    service_id: str,
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Cliente confirma que abordó la unidad → estado en_curso.

    Doble validación: solo funciona después de que el conductor marcó llegada.
    Evita cobros de servicios no iniciados.
    """
    try:
        result = await mobility_service.confirm_client_arrival(
            service_id=service_id,
            client_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Abordaje confirmado. El servicio está en curso.",
        "service": result["service"],
    }


@router.post("/{service_id}/notify-completed")
async def notify_service_completed(
    service_id: str,
    payload: dict | None = Body(default=None),
    user: dict = Depends(require_subscription),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Conductor notifica que el servicio fue completado → estado pending_release.

    El cliente recibe una alerta y tiene hasta 30 minutos para confirmar el pago.
    Si no confirma, el conductor puede abrir una Disputa de Cobro.
    Opcionalmente, el conductor puede indicar la tarifa final (±20% del estimado).
    """
    if not _is_driver_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo conductores pueden notificar completado")

    fare_override = None
    if isinstance(payload, dict):
        fare_override = payload.get("fare")

    try:
        result = await mobility_service.notify_completed(
            service_id=service_id,
            driver_user_id=user["user_id"],
            fare_override=fare_override,
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Servicio marcado como completado. Esperando confirmación de pago del cliente.",
        "service": result["service"],
    }


@router.post("/{service_id}/confirm-payment")
async def confirm_payment(
    service_id: str,
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Cliente libera el pago → estado finalizado.

    Captura el hold y acredita al conductor. Después ambos deben calificarse.
    """
    try:
        result = await mobility_service.client_confirm_payment(
            service_id=service_id,
            client_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Pago confirmado. El servicio fue cerrado exitosamente.",
        "service": result["service"],
        "hold_capture": result["hold_capture"],
        "driver_payout": result["driver_payout"],
    }


@router.post("/{service_id}/payment-dispute")
async def open_payment_dispute(
    service_id: str,
    payload: dict = Body(...),
    user: dict = Depends(require_subscription),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Conductor abre una Disputa de Cobro si el cliente no confirma el pago.

    Solo disponible desde estado pending_release.
    Un admin revisará el caso y emitirá un strike al responsable.
    """
    if not _is_driver_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo conductores pueden abrir disputas de cobro")

    reason = payload.get("reason", "").strip() if isinstance(payload, dict) else ""
    if not reason:
        raise HTTPException(status_code=400, detail="Debes indicar el motivo de la disputa")

    try:
        result = await mobility_service.driver_open_payment_dispute(
            service_id=service_id,
            driver_user_id=user["user_id"],
            reason=reason,
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Disputa de cobro abierta. Un admin revisará el caso.",
        "service": result["service"],
        "dispute": result["dispute"],
    }


@router.post("/{service_id}/impugn")
async def impugn_false_completion(
    service_id: str,
    payload: dict = Body(...),
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Cliente impugna completado falso: conductor marcó 'completado' sin llegar al destino.

    Solo disponible desde estado pending_release.
    Un admin revisará y emitirá un strike al conductor si se verifica el fraude.
    """
    reason = payload.get("reason", "").strip() if isinstance(payload, dict) else ""
    if not reason:
        raise HTTPException(status_code=400, detail="Debes indicar el motivo de la impugnación")

    try:
        result = await mobility_service.client_open_false_completion_dispute(
            service_id=service_id,
            client_user_id=user["user_id"],
            reason=reason,
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Impugnación registrada. Un admin revisará el caso.",
        "service": result["service"],
        "dispute": result["dispute"],
    }


@router.post("/disputes/{dispute_id}/resolve")
async def resolve_service_dispute(
    dispute_id: str,
    payload: dict = Body(...),
    user: dict = Depends(require_admin_mfa),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Admin resuelve una disputa de servicio e impone el strike correspondiente.

    outcome='driver_wins': cliente recibe strike, se libera el pago al conductor.
    outcome='client_wins': conductor recibe strike, se reembolsa al cliente.

    Requiere MFA (header X-MFA-Token) — la dependencia ya valida rol admin.
    """
    resolution = payload.get("resolution", "").strip() if isinstance(payload, dict) else ""
    outcome = payload.get("outcome", "").strip() if isinstance(payload, dict) else ""

    if not resolution:
        raise HTTPException(status_code=400, detail="Se requiere 'resolution'")
    if outcome not in {"driver_wins", "client_wins"}:
        raise HTTPException(
            status_code=400,
            detail="'outcome' debe ser 'driver_wins' o 'client_wins'",
        )

    try:
        result = await mobility_service.resolve_service_dispute(
            dispute_id=dispute_id,
            admin_user_id=user["user_id"],
            resolution=resolution,
            outcome=outcome,
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Disputa resuelta",
        "dispute": result["dispute"],
        "service": result["service"],
        "strike": result["strike"],
        "hold_result": result["hold_result"],
        "driver_payout": result["driver_payout"],
    }


# ─────────────────────── FORZADO ADMIN / DISPONIBILIDAD ──────────────────────

@router.post("/{service_id}/complete")
async def complete_service(
    service_id: str,
    payload: dict | None = Body(default=None),
    user: dict = Depends(require_admin_mfa),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    """Finalización forzada por admin desde cualquier estado activo.

    Los conductores deben usar /notify-completed → el cliente confirma con /confirm-payment.

    Requiere MFA (header X-MFA-Token) — la dependencia ya valida rol admin.
    """
    fare_override = None
    if isinstance(payload, dict):
        fare_override = payload.get("fare")
    try:
        result = await mobility_service.complete_service(
            service_id=service_id,
            actor_user_id=user["user_id"],
            is_admin=True,
            fare_override=fare_override,
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {
        "message": "Servicio finalizado (forzado por admin)",
        "service": result["service"],
        "hold_capture": result["hold_capture"],
        "driver_payout": result["driver_payout"],
    }


@router.post("/{service_id}/reject")
async def reject_service(
    service_id: str,
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    if not _is_driver_role(user.get("role")) and not _is_admin_role(user.get("role")):
        raise HTTPException(status_code=403, detail="Solo conductores pueden rechazar ofertas")
    try:
        result = await mobility_service.reject_assignment(
            service_id=service_id,
            driver_user_id=user["user_id"],
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {"message": "Oferta rechazada", **result}


@router.post("/{service_id}/cancel")
async def cancel_service(
    service_id: str,
    payload: dict | None = Body(default=None),
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    reason = payload.get("reason") if isinstance(payload, dict) else None
    try:
        result = await mobility_service.cancel_service(
            service_id=service_id,
            actor_user_id=user["user_id"],
            reason=reason,
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {"message": "Servicio cancelado", **result}


@router.post("/{service_id}/rate")
async def rate_service(
    service_id: str,
    payload: dict = Body(...),
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    score = payload.get("score") if isinstance(payload, dict) else None
    comment = payload.get("comment") if isinstance(payload, dict) else None
    if not isinstance(score, int) or score < 1 or score > 5:
        raise HTTPException(status_code=422, detail="La calificación debe ser un número entre 1 y 5")
    try:
        result = await mobility_service.rate_service(
            service_id=service_id,
            rater_user_id=user["user_id"],
            score=score,
            comment=comment,
        )
    except Exception as exc:
        _map_service_exception(exc)
    return {"message": "Calificación registrada", "rating": result}


@router.get("/provider/availability")
async def get_provider_availability(
    user: dict = Depends(get_current_user),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    role = user.get("role")
    if not _is_provider_availability_role(role) and not _is_admin_role(role):
        raise HTTPException(
            status_code=403, detail="Solo conductores o repartidores pueden consultar disponibilidad"
        )
    try:
        avail = await mobility_service.get_provider_availability(driver_user_id=user["user_id"])
    except Exception as exc:
        _map_service_exception(exc)
    return {"availability": avail}


@router.post("/provider/availability")
async def update_provider_availability(
    availability: dict = Body(...),
    user: dict = Depends(require_subscription),
    mobility_service: MobilityService = Depends(get_mobility_service),
):
    role = user.get("role")
    if not _is_provider_availability_role(role) and not _is_admin_role(role):
        raise HTTPException(
            status_code=403, detail="Solo conductores o repartidores pueden actualizar disponibilidad"
        )

    location = availability.get("location") if isinstance(availability, dict) else None
    current_lat = None
    current_lon = None
    if isinstance(location, dict):
        current_lat = location.get("latitude")
        current_lon = location.get("longitude")
    is_available = (
        bool(availability.get("is_available", True)) if isinstance(availability, dict) else True
    )

    if role == "conductor" and is_available:
        vehicle = user.get("vehicle") or {}
        if not vehicle.get("is_verified"):
            v_status = vehicle.get("verification_status") or "unsubmitted"
            if v_status == "pending":
                raise HTTPException(
                    status_code=403,
                    detail="Tu vehículo está pendiente de verificación por un administrador. Podrás ponerte en línea al ser aprobado.",
                )
            if v_status == "rejected":
                reason = vehicle.get("verification_rejection_reason") or "Revisa la placa y la foto enviada."
                raise HTTPException(
                    status_code=403,
                    detail=f"Tu vehículo fue rechazado: {reason}",
                )
            raise HTTPException(
                status_code=403,
                detail="Debes registrar la placa y una foto de tu vehículo para verificación antes de ponerte en línea.",
            )

    try:
        availability_row = await mobility_service.set_provider_availability(
            driver_user_id=user["user_id"],
            is_available=is_available,
            current_lat=current_lat,
            current_lon=current_lon,
        )
    except Exception as exc:
        _map_service_exception(exc)

    return {"message": "Disponibilidad actualizada", "availability": availability_row}
