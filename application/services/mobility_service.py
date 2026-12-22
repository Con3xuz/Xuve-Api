from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from math import atan2, cos, radians, sin, sqrt
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from application.services.geo_service import (
    CoverageValidationError,
    GeoService,
    estimate_fallback_duration_seconds,
    estimate_service_fare_usd,
)

from application.services.wallet_service import WalletService
from infrastructure.models.identity import Session as UserSession, User
from infrastructure.models.mobility import (
    ProviderAvailability,
    Rating,
    Service,
    ServiceAssignment,
    ServiceDispute,
)
from infrastructure.repositories.mobility_repository import (
    DuplicateServiceDisputeError,
    IllegalServiceTransitionError,
    MobilityRepository,
)
from utils.address_privacy import (
    PUBLIC_COORD_DECIMALS,
    truncate_coordinate,
)
from utils.distributed_lock import acquire as _acquire_lock
from utils.observability import get_logger, log_event

MONEY_QUANT = Decimal("0.01")
MATCH_CANDIDATE_POOL = 25
MAX_MATCH_RETRIES = 3
ASSIGNMENT_TIMEOUT_SECONDS = 30
DEFAULT_SERVICE_TIMEOUT_SECONDS = 180
PENDING_RELEASE_ALERT_MINUTES = 30
STRIKE_AUTO_BAN_THRESHOLD = 3

# F-A1: parámetros server-side para el cálculo de tarifa. La tarifa que envía
# el cliente es advisoria; la fuente de verdad para crear el hold es esta
# fórmula calculada en el backend a partir de las coordenadas pickup/dropoff.
FARE_BASE_USD = Decimal("1.50")
FARE_PER_KM_USD = Decimal("0.50")
FARE_PER_MINUTE_USD = Decimal("0.08")
FARE_MIN_USD = Decimal("2.00")
FARE_SURGE_MULTIPLIER = Decimal("1.00")
FARE_CLIENT_TOLERANCE = Decimal("0.30")  # log si |client - server| / server > 30%

logger = get_logger(__name__)

P2P_PAYMENT_METHODS: frozenset[str] = frozenset({"efectivo", "pago_movil", "p2p"})

# Estados desde los cuales un admin puede forzar finalización
ADMIN_FORCE_COMPLETE_STATUSES = frozenset({
    "asignado", "conductor_llego", "en_curso", "pending_release", "en_disputa_cobro"
})


class MobilityServiceError(Exception):
    """Base mobility service error."""


class ServiceNotFoundError(MobilityServiceError):
    pass


class InvalidStateTransitionError(MobilityServiceError, IllegalServiceTransitionError):
    """Transición de estado inválida.

    Hereda de ``IllegalServiceTransitionError`` para que el CAS atómico de
    ``update_service_status`` (M-A2) sea capturado por los mismos handlers
    que ya manejan transiciones inválidas a nivel de aplicación.
    """
    pass


class AuthorizationError(MobilityServiceError):
    pass


class PendingRatingRequiredError(MobilityServiceError):
    pass

class InvalidServiceRequestError(MobilityServiceError):
    pass


class ServiceDisputeNotFoundError(MobilityServiceError):
    pass


class MobilityService:
    def __init__(
        self,
        session: AsyncSession,
        mobility_repository: MobilityRepository,
        wallet_service: WalletService,
        geo_service: GeoService | None = None,
    ):
        self.session = session
        self.mobility_repository = mobility_repository
        self.wallet_service = wallet_service
        self.geo_service = geo_service or GeoService()

    # ─────────────────────── SOLICITUD DE SERVICIO ───────────────────────────

    async def request_service(
        self,
        *,
        client_user_id: str,
        pickup_lat: float,
        pickup_lng: float,
        dropoff_lat: float,
        dropoff_lng: float,
        estimated_fare: float | None = None,
        payment_method: str | None = None,
        pickup_address: str | None = None,
        dropoff_address: str | None = None,
        pickup_place_id: str | None = None,
        dropoff_place_id: str | None = None,
        pickup_reference: str | None = None,
        dropoff_reference: str | None = None,
        coverage_zone_id: str | None = None,
        route_distance_meters: int | None = None,
        route_duration_seconds: int | None = None,
        route_provider: str | None = None,
        pickup_pin_confirmed: bool = False,
        dropoff_pin_confirmed: bool = False,
    ) -> dict[str, Any]:
        pickup_reference = (pickup_reference or "").strip()
        dropoff_reference = dropoff_reference.strip() if dropoff_reference else None

        if len(pickup_reference) < 4:
            raise InvalidServiceRequestError(
                "Debes indicar una referencia válida para el punto de recogida"
            )
        if not pickup_pin_confirmed:
            raise InvalidServiceRequestError(
                "Debes confirmar el pin del punto de recogida antes de solicitar el servicio"
            )
        coverage = self.geo_service.validate_coverage(
            latitude=pickup_lat,
            longitude=pickup_lng,
        )
        if not coverage["is_covered"]:
            raise CoverageValidationError(
                "El punto de recogida está fuera de la zona de cobertura"
            )

        if coverage_zone_id and coverage_zone_id != coverage["zone_id"]:
            log_event(
                logger,
                "ride.coverage_zone_mismatch",
                client_user_id=client_user_id,
                provided_zone_id=coverage_zone_id,
                server_zone_id=coverage["zone_id"],
            )

        route_metrics = await self.geo_service.get_route_metrics(
            origin_lat=pickup_lat,
            origin_lng=pickup_lng,
            destination_lat=dropoff_lat,
            destination_lng=dropoff_lng,
        )
        # F-A1: Calcular la tarifa SIEMPRE en el servidor a partir de las
        # coordenadas. La tarifa enviada por el cliente es advisoria —
        # confiar en ella permitía a un usuario malicioso crear holds por
        # USD 0.01 contra viajes reales.
        fare_estimate = self._compute_server_fare(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            dropoff_lat=dropoff_lat,
            dropoff_lng=dropoff_lng,
            route_distance_meters=route_metrics["distance_meters"],
            route_duration_seconds=route_metrics["duration_seconds"],
        )
        if fare_estimate <= 0:
            raise InvalidStateTransitionError("Tarifa estimada inválida")

        if estimated_fare is not None:
            try:
                client_fare = self._money(estimated_fare)
            except (InvalidStateTransitionError, MobilityServiceError, ValueError):
                client_fare = None
            if client_fare and client_fare > 0:
                deviation = abs(client_fare - fare_estimate) / fare_estimate
                if deviation > FARE_CLIENT_TOLERANCE:
                    log_event(
                        logger,
                        "ride.fare_estimate_mismatch",
                        client_user_id=client_user_id,
                        client_fare=float(client_fare),
                        server_fare=float(fare_estimate),
                        deviation=float(deviation),
                    )

        if (
            route_distance_meters is not None
            and route_duration_seconds is not None
            and (
                route_distance_meters != route_metrics["distance_meters"]
                or route_duration_seconds != route_metrics["duration_seconds"]
            )
        ):
            log_event(
                logger,
                "ride.route_quote_mismatch",
                client_user_id=client_user_id,
                client_distance_meters=route_distance_meters,
                client_duration_seconds=route_duration_seconds,
                client_provider=route_provider,
                server_distance_meters=route_metrics["distance_meters"],
                server_duration_seconds=route_metrics["duration_seconds"],
                server_provider=route_metrics["provider"],
            )

        client_uuid = self._parse_uuid(client_user_id)

        # Bloqueo por valoración pendiente — el cliente debe calificar su último servicio
        has_pending = await self.mobility_repository.has_unrated_finalizado_service(
            client_id=client_uuid
        )
        if has_pending:
            raise PendingRatingRequiredError(
                "Debes calificar tu último servicio antes de solicitar uno nuevo"
            )

        try:
            service = await self.mobility_repository.create_service(
                client_id=client_uuid,
                origin_lat=pickup_lat,
                origin_lon=pickup_lng,
                dest_lat=dropoff_lat,
                dest_lon=dropoff_lng,
                fare_estimate=fare_estimate,
                status="solicitado",
                pickup_address=pickup_address,
                dropoff_address=dropoff_address,
                pickup_place_id=pickup_place_id,
                dropoff_place_id=dropoff_place_id,
                pickup_reference=pickup_reference,
                dropoff_reference=dropoff_reference,
                coverage_zone_id=coverage["zone_id"],
                route_distance_meters=route_metrics["distance_meters"],
                route_duration_seconds=route_metrics["duration_seconds"],
                route_provider=route_metrics["provider"],
                pickup_pin_confirmed=pickup_pin_confirmed,
                dropoff_pin_confirmed=dropoff_pin_confirmed,
            )

            is_p2p = (payment_method or "").lower() in P2P_PAYMENT_METHODS
            if is_p2p:
                hold = {"hold": None}
            else:
                hold = await self.wallet_service.process_payment_hold(
                    user_id=client_user_id,
                    amount_usd=fare_estimate,
                    reason="ride_fare_hold",
                    reference_id=str(service.id),
                    origin_service="mobility",
                    auto_commit=False,
                )

            assignments: list[ServiceAssignment] = []
            assignment = await self._dispatch_next_assignment(service=service)
            if assignment:
                assignments.append(assignment)

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        log_event(
            logger,
            "ride.requested",
            service_id=str(service.id),
            client_user_id=client_user_id,
            estimated_fare=float(fare_estimate),
            assignment_count=len(assignments),
            coverage_zone_id=coverage["zone_id"],
            route_provider=route_metrics["provider"],
            route_distance_meters=route_metrics["distance_meters"],
            route_duration_seconds=route_metrics["duration_seconds"],
        )

        return {
            "service": self._serialize_service(service),
            "hold": hold["hold"],
            "assignments": [self._serialize_assignment(a) for a in assignments],
            "matching_policy": {
                "assignment_timeout_seconds": ASSIGNMENT_TIMEOUT_SECONDS,
                "max_retries": MAX_MATCH_RETRIES,
            },
        }

    # ──────────────────── DISPONIBILIDAD DEL CONDUCTOR ───────────────────────

    async def set_provider_availability(
        self,
        *,
        driver_user_id: str,
        is_available: bool,
        current_lat: float | None = None,
        current_lon: float | None = None,
    ) -> dict[str, Any]:
        driver_uuid = self._parse_uuid(driver_user_id)
        status = "online" if is_available else "offline"
        try:
            availability = await self.mobility_repository.upsert_provider_availability(
                driver_id=driver_uuid,
                status=status,
                current_lat=current_lat,
                current_lon=current_lon,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        # El propio conductor recibe su ubicación con precisión completa;
        # consumidores externos pasan por _serialize_availability() en su
        # forma por defecto (enmascarada).
        return self._serialize_availability(availability, full_precision=True)

    # ─────────────────────── CICLO DE VIDA DEL SERVICIO ──────────────────────

    async def accept_assignment(
        self,
        *,
        service_id: str,
        driver_user_id: str,
    ) -> dict[str, Any]:
        service_uuid = self._parse_uuid(service_id)
        driver_uuid = self._parse_uuid(driver_user_id)
        now = datetime.now(timezone.utc)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.status != "solicitado":
                raise InvalidStateTransitionError("Servicio no está en estado solicitado")

            assignment = await self.mobility_repository.get_assignment_for_service_and_driver(
                service_id=service_uuid,
                driver_id=driver_uuid,
                for_update=True,
            )
            if not assignment:
                raise AuthorizationError("No tienes asignación pendiente para este servicio")
            if assignment.status != "pendiente":
                raise InvalidStateTransitionError("La asignación ya fue procesada")
            if assignment.expires_at and assignment.expires_at <= now:
                raise InvalidStateTransitionError(
                    "La oferta de asignación expiró, espera el próximo intento"
                )

            await self.mobility_repository.update_assignment_status(
                assignment=assignment,
                status="aceptado",
                responded_at=now,
            )
            await self.mobility_repository.reject_other_assignments(
                service_id=service_uuid,
                accepted_driver_id=driver_uuid,
            )
            service = await self.mobility_repository.update_service_status(
                service=service,
                status="asignado",
                assigned_driver_id=driver_uuid,
            )
            await self.mobility_repository.upsert_provider_availability(
                driver_id=driver_uuid,
                status="ocupado",
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        log_event(
            logger,
            "ride.assignment_accepted",
            service_id=str(service.id),
            driver_user_id=driver_user_id,
            service_status=service.status,
        )

        return {
            "service": self._serialize_service(service),
            "assignment": self._serialize_assignment(assignment),
        }

    async def start_service(
        self,
        *,
        service_id: str,
        driver_user_id: str,
    ) -> dict[str, Any]:
        """Conductor marca 'Llegué al sitio de recogida' → asignado → conductor_llego."""
        service_uuid = self._parse_uuid(service_id)
        driver_uuid = self._parse_uuid(driver_user_id)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.status != "asignado":
                raise InvalidStateTransitionError("Servicio no está en estado asignado")
            if service.assigned_driver_id != driver_uuid:
                raise AuthorizationError("Solo el conductor asignado puede marcar llegada")

            service = await self.mobility_repository.update_service_status(
                service=service,
                status="conductor_llego",
                driver_arrived_at=datetime.now(timezone.utc),
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "ride.driver_arrived",
            service_id=str(service.id),
            driver_user_id=driver_user_id,
        )
        await self._notify_user(
            user_id=str(service.client_id),
            notification_type="driver_arrived",
            title="El conductor llegó",
            body="El conductor llegó al punto de recogida. Confirma que abordaste la unidad.",
            data={"service_id": service_id},
        )
        return {"service": self._serialize_service(service)}

    async def confirm_client_arrival(
        self,
        *,
        service_id: str,
        client_user_id: str,
    ) -> dict[str, Any]:
        """Cliente confirma que abordó la unidad → conductor_llego → en_curso."""
        service_uuid = self._parse_uuid(service_id)
        client_uuid = self._parse_uuid(client_user_id)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.client_id != client_uuid:
                raise AuthorizationError("Solo el cliente puede confirmar el abordaje")
            if service.status != "conductor_llego":
                raise InvalidStateTransitionError(
                    f"No puedes confirmar abordaje en estado '{service.status}'. "
                    "El conductor debe marcar llegada primero."
                )

            service = await self.mobility_repository.update_service_status(
                service=service,
                status="en_curso",
                started_at=datetime.now(timezone.utc),
                passenger_boarded_at=datetime.now(timezone.utc),
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "ride.passenger_boarded",
            service_id=str(service.id),
            client_user_id=client_user_id,
        )
        await self._notify_user(
            user_id=str(service.assigned_driver_id) if service.assigned_driver_id else None,
            notification_type="passenger_boarded",
            title="Cliente a bordo",
            body="El cliente confirmó que abordó la unidad. ¡Puedes iniciar el viaje!",
            data={"service_id": service_id},
        )
        return {"service": self._serialize_service(service), "boarded": True}

    async def notify_completed(
        self,
        *,
        service_id: str,
        driver_user_id: str,
        fare_override: float | None = None,
    ) -> dict[str, Any]:
        """Conductor marca 'Servicio Completado' → en_curso → pending_release.

        Dispara el temporizador para que el cliente confirme el pago.
        """
        service_uuid = self._parse_uuid(service_id)
        driver_uuid = self._parse_uuid(driver_user_id)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.status != "en_curso":
                raise InvalidStateTransitionError("El servicio no está en curso")
            if service.assigned_driver_id != driver_uuid:
                raise AuthorizationError("Solo el conductor asignado puede notificar completado")

            fare_estimate = self._money(service.fare_estimate or Decimal("0"))
            final_fare: Decimal | None = None
            if fare_override is not None:
                requested = self._money(fare_override)
                max_allowed = (fare_estimate * Decimal("1.20")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                min_allowed = (fare_estimate * Decimal("0.80")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                if requested > max_allowed or requested < min_allowed:
                    raise AuthorizationError(
                        f"Tarifa fuera del rango permitido. "
                        f"Estimado: {fare_estimate}, permitido: [{min_allowed}, {max_allowed}]"
                    )
                final_fare = requested

            now = datetime.now(timezone.utc)
            service = await self.mobility_repository.update_service_status(
                service=service,
                status="pending_release",
                driver_completed_at=now,
                pending_release_since=now,
                fare_final=final_fare,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "ride.notify_completed",
            service_id=str(service.id),
            driver_user_id=driver_user_id,
        )
        await self._notify_user(
            user_id=str(service.client_id),
            notification_type="service_pending_release",
            title="Conductor marcó el servicio como completado",
            body=(
                "El conductor indicó que el servicio fue completado. "
                "Confirma el pago para cerrar el servicio o abre una disputa si hay un problema."
            ),
            data={
                "service_id": service_id,
                "pending_release_minutes": PENDING_RELEASE_ALERT_MINUTES,
            },
        )
        return {"service": self._serialize_service(service)}

    async def client_confirm_payment(
        self,
        *,
        service_id: str,
        client_user_id: str,
    ) -> dict[str, Any]:
        """Cliente libera el pago → pending_release → finalizado."""
        service_uuid = self._parse_uuid(service_id)
        client_uuid = self._parse_uuid(client_user_id)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.client_id != client_uuid:
                raise AuthorizationError("Solo el cliente puede confirmar el pago")
            if service.status != "pending_release":
                raise InvalidStateTransitionError(
                    f"No puedes confirmar pago en estado '{service.status}'"
                )

            # W-A5: el monto a capturar se toma del hold (snapshot inmutable
            # creado al solicitar el servicio), NO de service.fare_estimate
            # que es mutable. Esto previene manipulación post-creación que
            # haría que el cliente pague menos (o nada) y el conductor reciba
            # menos USD de los acordados.
            hold_snapshot = await self.wallet_service.get_active_hold_by_reference(
                user_id=str(service.client_id),
                reference_id=str(service.id),
                for_update=True,
            )
            if not hold_snapshot:
                raise InvalidStateTransitionError(
                    "No existe un hold activo para este servicio"
                )
            try:
                fare = self._money(hold_snapshot["amount_usd"])
            except (KeyError, TypeError, ValueError) as exc:
                raise InvalidStateTransitionError("Hold del servicio inválido") from exc
            if fare <= 0:
                raise InvalidStateTransitionError("Tarifa del servicio inválida")

            hold_capture = await self.wallet_service.capture_hold_by_reference(
                user_id=str(service.client_id),
                reference_id=str(service.id),
                amount_usd=fare,
                auto_commit=False,
            )

            payout = None
            if service.assigned_driver_id:
                payout = await self.wallet_service.credit_wallet(
                    user_id=str(service.assigned_driver_id),
                    amount_usd=fare,
                    entry_type="SERVICE_EARNING",
                    description=f"Liquidación de servicio {service.id}",
                    reference=str(service.id),
                    auto_commit=False,
                )

            service = await self.mobility_repository.update_service_status(
                service=service,
                status="finalizado",
                fare_final=fare,
                finished_at=datetime.now(timezone.utc),
            )

            if service.assigned_driver_id:
                await self.mobility_repository.upsert_provider_availability(
                    driver_id=service.assigned_driver_id,
                    status="online",
                )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "ride.payment_confirmed_by_client",
            service_id=str(service.id),
            client_user_id=client_user_id,
            fare=float(fare),
        )
        await self._notify_user(
            user_id=str(service.assigned_driver_id) if service.assigned_driver_id else None,
            notification_type="payment_released",
            title="Pago liberado",
            body=f"El cliente confirmó el pago. Se acreditó {fare} a tu billetera.",
            data={"service_id": service_id},
        )
        return {
            "service": self._serialize_service(service),
            "hold_capture": hold_capture,
            "driver_payout": payout,
        }

    async def driver_open_payment_dispute(
        self,
        *,
        service_id: str,
        driver_user_id: str,
        reason: str,
    ) -> dict[str, Any]:
        """Conductor abre Disputa de Cobro si el cliente no confirma → pending_release → en_disputa_cobro."""
        service_uuid = self._parse_uuid(service_id)
        driver_uuid = self._parse_uuid(driver_user_id)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.assigned_driver_id != driver_uuid:
                raise AuthorizationError("Solo el conductor asignado puede abrir una disputa de cobro")
            if service.status != "pending_release":
                raise InvalidStateTransitionError(
                    "Solo puedes abrir una disputa de cobro cuando el servicio está en 'pending_release'"
                )

            # M-A3: lock the row at lookup time so concurrent dispute opens
            # serialize. The UNIQUE(service_id) constraint is the final guard
            # if a competing transaction sneaks in before commit.
            existing = await self.mobility_repository.get_service_dispute_by_service_id(
                service_id=service_uuid,
                for_update=True,
            )
            if existing:
                raise InvalidStateTransitionError("Ya existe una disputa para este servicio")

            dispute = await self.mobility_repository.create_service_dispute(
                service_id=service_uuid,
                complainant_id=driver_uuid,
                accused_id=service.client_id,
                dispute_type="no_pago",
                reason=reason.strip(),
            )
            service = await self.mobility_repository.update_service_status(
                service=service,
                status="en_disputa_cobro",
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "ride.payment_dispute_opened",
            service_id=str(service.id),
            driver_user_id=driver_user_id,
        )
        await self._notify_admins_service_dispute(
            service_id=service_id,
            dispute_id=str(dispute.id),
            dispute_type="no_pago",
        )
        await self._notify_user(
            user_id=str(service.client_id),
            notification_type="payment_dispute_opened",
            title="Disputa de cobro abierta",
            body="El conductor abrió una disputa porque no recibiste confirmar el pago. Un admin revisará el caso.",
            data={"service_id": service_id, "dispute_id": str(dispute.id)},
        )
        return {
            "service": self._serialize_service(service),
            "dispute": self._serialize_service_dispute(dispute),
        }

    async def client_open_false_completion_dispute(
        self,
        *,
        service_id: str,
        client_user_id: str,
        reason: str,
    ) -> dict[str, Any]:
        """Cliente impugna que el conductor marcó 'completado' sin llegar al destino → en_disputa_cobro."""
        service_uuid = self._parse_uuid(service_id)
        client_uuid = self._parse_uuid(client_user_id)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.client_id != client_uuid:
                raise AuthorizationError("Solo el cliente puede impugnar este servicio")
            if service.status != "pending_release":
                raise InvalidStateTransitionError(
                    "Solo puedes impugnar un servicio cuando está en 'pending_release'"
                )

            # M-A3: lock the row at lookup time so concurrent dispute opens
            # serialize. The UNIQUE(service_id) constraint is the final guard
            # if a competing transaction sneaks in before commit.
            existing = await self.mobility_repository.get_service_dispute_by_service_id(
                service_id=service_uuid,
                for_update=True,
            )
            if existing:
                raise InvalidStateTransitionError("Ya existe una disputa para este servicio")

            dispute = await self.mobility_repository.create_service_dispute(
                service_id=service_uuid,
                complainant_id=client_uuid,
                accused_id=service.assigned_driver_id or client_uuid,
                dispute_type="completado_falso",
                reason=reason.strip(),
            )
            service = await self.mobility_repository.update_service_status(
                service=service,
                status="en_disputa_cobro",
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "ride.false_completion_dispute_opened",
            service_id=str(service.id),
            client_user_id=client_user_id,
        )
        await self._notify_admins_service_dispute(
            service_id=service_id,
            dispute_id=str(dispute.id),
            dispute_type="completado_falso",
        )
        return {
            "service": self._serialize_service(service),
            "dispute": self._serialize_service_dispute(dispute),
        }

    async def resolve_service_dispute(
        self,
        *,
        dispute_id: str,
        admin_user_id: str,
        resolution: str,
        outcome: str,
    ) -> dict[str, Any]:
        """Admin resuelve una ServiceDispute.

        outcome='driver_wins': strike al cliente, se captura el pago, servicio → finalizado.
        outcome='client_wins': strike al conductor, se libera el hold, servicio → cancelado.
        """
        if outcome not in {"driver_wins", "client_wins"}:
            raise MobilityServiceError("outcome debe ser 'driver_wins' o 'client_wins'")

        dispute_uuid = self._parse_uuid(dispute_id)
        try:
            dispute = await self.mobility_repository.get_service_dispute_by_id(
                dispute_id=dispute_uuid,
                for_update=True,
            )
            if not dispute:
                raise ServiceDisputeNotFoundError("Disputa no encontrada")
            if dispute.status in {"resuelta", "cerrada"}:
                raise InvalidStateTransitionError("La disputa ya fue resuelta")

            service = await self.mobility_repository.get_service_by_id(
                service_id=dispute.service_id,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio asociado no encontrado")

            now = datetime.now(timezone.utc)
            hold_result: dict[str, Any] = {"status": "not_applicable"}
            payout = None

            if outcome == "driver_wins":
                # Capturar pago y acreditar al conductor
                fare = self._money(service.fare_final or service.fare_estimate or Decimal("0"))
                if fare > 0:
                    try:
                        hold_result = await self.wallet_service.capture_hold_by_reference(
                            user_id=str(service.client_id),
                            reference_id=str(service.id),
                            amount_usd=fare,
                            auto_commit=False,
                        )
                    except Exception:
                        hold_result = {"status": "no_hold_found"}

                    if service.assigned_driver_id:
                        payout = await self.wallet_service.credit_wallet(
                            user_id=str(service.assigned_driver_id),
                            amount_usd=fare,
                            entry_type="SERVICE_EARNING",
                            description=f"Pago por disputa resuelta {service.id}",
                            reference=str(service.id),
                            auto_commit=False,
                        )

                new_dispute_status = "resuelta"
                new_service_status = "finalizado"
                strike_target = service.client_id
                strike_reason = f"No liberación de pago verificada — servicio {service.id}"

            else:  # client_wins
                # Liberar hold al cliente
                try:
                    active_hold = await self.wallet_service.get_active_hold_by_reference(
                        user_id=str(service.client_id),
                        reference_id=str(service.id),
                        for_update=True,
                    )
                    if active_hold:
                        hold_result = await self.wallet_service.release_hold(
                            user_id=str(service.client_id),
                            hold_id=active_hold["hold_id"],
                            auto_commit=False,
                        )
                except Exception:
                    hold_result = {"status": "no_hold_found"}

                new_dispute_status = "cerrada"
                new_service_status = "cancelado"
                strike_target = service.assigned_driver_id
                strike_reason = f"Completado falso verificado — servicio {service.id}"

            dispute = await self.mobility_repository.update_service_dispute(
                dispute=dispute,
                status=new_dispute_status,
                resolution=resolution.strip(),
                resolved_at=now,
            )
            service = await self.mobility_repository.update_service_status(
                service=service,
                status=new_service_status,
                finished_at=now if new_service_status == "finalizado" else None,
                canceled_at=now if new_service_status == "cancelado" else None,
                cancellation_reason=(
                    "dispute_client_wins" if new_service_status == "cancelado" else None
                ),
            )

            strike_result: dict[str, Any] = {}
            if strike_target:
                strike_result = await self._issue_strike_inline(
                    user_id=strike_target,
                    reason=strike_reason,
                )

            if new_service_status == "finalizado" and service.assigned_driver_id:
                await self.mobility_repository.upsert_provider_availability(
                    driver_id=service.assigned_driver_id,
                    status="online",
                )

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "ride.dispute_resolved",
            dispute_id=dispute_id,
            admin_user_id=admin_user_id,
            outcome=outcome,
            strike_result=strike_result,
        )

        # Notificar a ambas partes
        winner_id = str(service.assigned_driver_id) if outcome == "driver_wins" else str(service.client_id)
        loser_id = str(service.client_id) if outcome == "driver_wins" else str(service.assigned_driver_id or "")
        await self._notify_user(
            user_id=winner_id,
            notification_type="dispute_resolved_winner",
            title="Disputa resuelta a tu favor",
            body="El admin resolvió la disputa a tu favor.",
            data={"service_id": str(service.id), "dispute_id": dispute_id},
        )
        if loser_id:
            ban_msg = " Tu cuenta ha sido suspendida." if strike_result.get("was_banned") else ""
            await self._notify_user(
                user_id=loser_id,
                notification_type="dispute_resolved_loser",
                title="Disputa resuelta",
                body=f"La disputa fue resuelta en tu contra. Recibes un strike.{ban_msg}",
                data={"service_id": str(service.id), "dispute_id": dispute_id},
            )

        return {
            "dispute": self._serialize_service_dispute(dispute),
            "service": self._serialize_service(service),
            "hold_result": hold_result,
            "driver_payout": payout,
            "strike": strike_result,
        }

    async def complete_service(
        self,
        *,
        service_id: str,
        actor_user_id: str,
        is_admin: bool,
        fare_override: float | None = None,
    ) -> dict[str, Any]:
        """Finalización forzada por admin desde cualquier estado activo."""
        if not is_admin:
            raise AuthorizationError(
                "Usa /notify-completed para notificar la finalización. "
                "El cliente debe confirmar el pago."
            )

        service_uuid = self._parse_uuid(service_id)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid,
                for_update=True,
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.status not in ADMIN_FORCE_COMPLETE_STATUSES:
                raise InvalidStateTransitionError(
                    f"No se puede finalizar un servicio en estado '{service.status}'"
                )

            fare_estimate = self._money(service.fare_estimate or Decimal("0"))
            fare = (
                self._money(fare_override)
                if fare_override is not None
                else self._money(service.fare_final or fare_estimate)
            )
            if fare <= 0:
                raise InvalidStateTransitionError("Tarifa final inválida")

            hold_capture = await self.wallet_service.capture_hold_by_reference(
                user_id=str(service.client_id),
                reference_id=str(service.id),
                amount_usd=fare,
                auto_commit=False,
            )

            payout = None
            if service.assigned_driver_id:
                payout = await self.wallet_service.credit_wallet(
                    user_id=str(service.assigned_driver_id),
                    amount_usd=fare,
                    entry_type="SERVICE_EARNING",
                    description=f"Liquidación admin de servicio {service.id}",
                    reference=str(service.id),
                    auto_commit=False,
                )

            service = await self.mobility_repository.update_service_status(
                service=service,
                status="finalizado",
                fare_final=fare,
                finished_at=datetime.now(timezone.utc),
            )

            if service.assigned_driver_id:
                await self.mobility_repository.upsert_provider_availability(
                    driver_id=service.assigned_driver_id,
                    status="online",
                )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        log_event(
            logger,
            "ride.admin_force_completed",
            service_id=str(service.id),
            actor_user_id=actor_user_id,
            final_fare=float(fare),
        )

        return {
            "service": self._serialize_service(service),
            "hold_capture": hold_capture,
            "driver_payout": payout,
        }

    # ──────────────────── LIFECYCLE / STALE SERVICES ─────────────────────────

    async def expire_stale_services(
        self, *, timeout_seconds: int = DEFAULT_SERVICE_TIMEOUT_SECONDS
    ) -> list[dict[str, Any]]:
        # M-A4: lock distribuido en Redis para que sólo un worker del clúster
        # ejecute la rutina a la vez. Sin esto, dos workers podrían marcar
        # ``pending_release_alerted=True`` y notificar dos veces al admin.
        async with _acquire_lock(
            "mobility:expire_stale_services", ttl_seconds=120
        ) as got_lock:
            if not got_lock:
                log_event(logger, "mobility.expire_stale.skip_locked")
                return []
            return await self._expire_stale_services_locked(
                timeout_seconds=timeout_seconds
            )

    async def _expire_stale_services_locked(
        self, *, timeout_seconds: int
    ) -> list[dict[str, Any]]:
        timeout_seconds = max(1, int(timeout_seconds))
        now = datetime.now(timezone.utc)
        lifecycle_events: list[dict[str, Any]] = []
        touched_state = False

        try:
            expired_assignments = await self.mobility_repository.expire_pending_assignments(
                timeout_seconds=ASSIGNMENT_TIMEOUT_SECONDS
            )
            if expired_assignments:
                touched_state = True

            service_ids_for_retry = {item.service_id for item in expired_assignments}
            for service_id in service_ids_for_retry:
                service = await self.mobility_repository.get_service_by_id(
                    service_id=service_id,
                    for_update=True,
                )
                if not service or service.status != "solicitado":
                    continue

                next_assignment = await self._dispatch_next_assignment(
                    service=service,
                    now=now,
                )
                if next_assignment:
                    lifecycle_events.append(
                        {
                            "event": "retry_dispatched",
                            "service": self._serialize_service(service),
                            "assignment": self._serialize_assignment(next_assignment),
                        }
                    )
                    touched_state = True
                    continue

                retry_count = await self._count_service_attempts(service_id=service.id)
                if retry_count >= MAX_MATCH_RETRIES:
                    cancelled_service, hold_resolution = (
                        await self._cancel_service_with_hold_resolution(
                            service=service,
                            reason="matching_max_retries",
                            now=now,
                        )
                    )
                    lifecycle_events.append(
                        {
                            "event": "cancelled_no_driver",
                            "service": self._serialize_service(cancelled_service),
                            "hold_resolution": hold_resolution,
                        }
                    )
                    touched_state = True

            stale_services = await self.mobility_repository.expire_stale_services(
                timeout_seconds=timeout_seconds
            )
            if stale_services:
                touched_state = True
            for service in stale_services:
                hold_resolution = await self._resolve_hold_for_service(service=service)
                lifecycle_events.append(
                    {
                        "event": "expired_timeout",
                        "service": self._serialize_service(service),
                        "hold_resolution": hold_resolution,
                    }
                )

            # Alertar admins sobre servicios en pending_release sin confirmar
            stale_pending = await self.mobility_repository.list_stale_pending_release_services(
                alert_after_minutes=PENDING_RELEASE_ALERT_MINUTES
            )
            for service in stale_pending:
                service.pending_release_alerted = True
                lifecycle_events.append(
                    {"event": "pending_release_alert", "service": self._serialize_service(service)}
                )
                touched_state = True
                await self._notify_admins_pending_release(service=service)

            if touched_state:
                await self.session.commit()
            return lifecycle_events
        except Exception:
            await self.session.rollback()
            raise

    # ──────────────────────────── QUERIES ────────────────────────────────────

    async def get_service(self, *, service_id: str) -> dict[str, Any]:
        service_uuid = self._parse_uuid(service_id)
        await self.expire_stale_services(timeout_seconds=DEFAULT_SERVICE_TIMEOUT_SECONDS)
        service = await self.mobility_repository.get_service_by_id(service_id=service_uuid)
        if not service:
            raise ServiceNotFoundError("Servicio no encontrado")
        return self._serialize_service(service)

    async def list_active_services_for_client(self, *, client_user_id: str) -> list[dict[str, Any]]:
        await self.expire_stale_services(timeout_seconds=DEFAULT_SERVICE_TIMEOUT_SECONDS)
        client_uuid = self._parse_uuid(client_user_id)
        services = await self.mobility_repository.list_active_services_for_client(
            client_id=client_uuid
        )
        return [self._serialize_service(service) for service in services]

    async def list_service_history_for_client(self, *, client_user_id: str) -> list[dict[str, Any]]:
        await self.expire_stale_services(timeout_seconds=DEFAULT_SERVICE_TIMEOUT_SECONDS)
        client_uuid = self._parse_uuid(client_user_id)
        services = await self.mobility_repository.list_service_history_for_client(
            client_id=client_uuid
        )
        return [self._serialize_service(service) for service in services]

    async def list_pending_services_for_driver(self, *, driver_user_id: str) -> list[dict[str, Any]]:
        await self.expire_stale_services(timeout_seconds=DEFAULT_SERVICE_TIMEOUT_SECONDS)
        driver_uuid = self._parse_uuid(driver_user_id)
        assignments = await self.mobility_repository.list_pending_assignments_for_driver(
            driver_id=driver_uuid
        )
        services: list[dict[str, Any]] = []
        for assignment in assignments:
            service = await self.mobility_repository.get_service_by_id(service_id=assignment.service_id)
            if service and service.status == "solicitado":
                item = self._serialize_service(service)
                item["assignment_id"] = str(assignment.id)
                item["assignment_expires_at"] = (
                    assignment.expires_at.isoformat() if assignment.expires_at else None
                )
                services.append(item)
        return services

    async def list_service_disputes(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        disputes = await self.mobility_repository.list_service_disputes(status=status, limit=limit)
        return [self._serialize_service_dispute(d) for d in disputes]

    async def list_active_services_for_driver(self, *, driver_user_id: str) -> list[dict[str, Any]]:
        await self.expire_stale_services(timeout_seconds=DEFAULT_SERVICE_TIMEOUT_SECONDS)
        driver_uuid = self._parse_uuid(driver_user_id)
        active_statuses = (
            "asignado",
            "conductor_llego",
            "en_curso",
            "pending_release",
            "en_disputa_cobro",
        )
        stmt = (
            select(Service)
            .where(
                Service.assigned_driver_id == driver_uuid,
                Service.status.in_(active_statuses),
            )
            .order_by(Service.created_at.desc())
        )
        res = await self.session.execute(stmt)
        services = list(res.scalars().all())
        return [self._serialize_service(s) for s in services]

    async def list_service_history_for_driver(
        self, *, driver_user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        driver_uuid = self._parse_uuid(driver_user_id)
        stmt = (
            select(Service)
            .where(
                Service.assigned_driver_id == driver_uuid,
                Service.status.in_(("finalizado", "cancelado")),
            )
            .order_by(Service.created_at.desc())
            .limit(limit)
        )
        res = await self.session.execute(stmt)
        services = list(res.scalars().all())
        return [self._serialize_service(s) for s in services]

    async def get_provider_availability(self, *, driver_user_id: str) -> dict[str, Any]:
        driver_uuid = self._parse_uuid(driver_user_id)
        stmt = select(ProviderAvailability).where(ProviderAvailability.driver_id == driver_uuid)
        avail = (await self.session.execute(stmt)).scalar_one_or_none()
        if not avail:
            return {
                "driver_id": str(driver_uuid),
                "status": "offline",
                "is_available": False,
                "current_lat": None,
                "current_lon": None,
                "last_seen_at": None,
            }
        data = self._serialize_availability(avail, full_precision=True)
        data["is_available"] = avail.status == "online"
        return data

    async def get_driver_stats(self, *, driver_user_id: str) -> dict[str, Any]:
        driver_uuid = self._parse_uuid(driver_user_id)
        today_start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        stmt_today = select(
            func.count(Service.id),
            func.coalesce(func.sum(func.coalesce(Service.fare_final, Service.fare_estimate, 0)), 0),
        ).where(
            Service.assigned_driver_id == driver_uuid,
            Service.status == "finalizado",
            Service.finished_at >= today_start,
        )
        row_today = (await self.session.execute(stmt_today)).one()
        today_trips = int(row_today[0] or 0)
        today_earnings = float(row_today[1] or 0.0)

        stmt_total = select(func.count(Service.id)).where(
            Service.assigned_driver_id == driver_uuid,
            Service.status == "finalizado",
        )
        total_trips = int((await self.session.execute(stmt_total)).scalar_one() or 0)
        avail = await self.get_provider_availability(driver_user_id=driver_user_id)
        return {
            "today_trips": today_trips,
            "today_earnings_usd": round(today_earnings, 2),
            "total_trips": total_trips,
            "availability": avail,
        }

    async def reject_assignment(
        self,
        *,
        service_id: str,
        driver_user_id: str,
    ) -> dict[str, Any]:
        service_uuid = self._parse_uuid(service_id)
        driver_uuid = self._parse_uuid(driver_user_id)
        now = datetime.now(timezone.utc)
        try:
            stmt = (
                select(ServiceAssignment)
                .where(
                    ServiceAssignment.service_id == service_uuid,
                    ServiceAssignment.driver_id == driver_uuid,
                )
                .with_for_update()
            )
            assignment = (await self.session.execute(stmt)).scalar_one_or_none()
            if not assignment:
                raise ServiceNotFoundError("Asignación no encontrada")
            if assignment.status != "pendiente":
                raise InvalidStateTransitionError("La oferta ya no está pendiente")
            assignment.status = "rechazado"
            assignment.responded_at = now
            await self.session.flush()

            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid, for_update=True
            )
            next_assignment = None
            if service and service.status == "solicitado":
                next_assignment = await self._dispatch_next_assignment(service=service, now=now)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return {
            "assignment": self._serialize_assignment(assignment),
            "reassigned": next_assignment is not None,
        }

    async def cancel_service(
        self,
        *,
        service_id: str,
        actor_user_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        service_uuid = self._parse_uuid(service_id)
        actor_uuid = self._parse_uuid(actor_user_id)
        now = datetime.now(timezone.utc)

        try:
            service = await self.mobility_repository.get_service_by_id(
                service_id=service_uuid, for_update=True
            )
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            is_client = service.client_id == actor_uuid
            is_driver = service.assigned_driver_id == actor_uuid
            if not is_client and not is_driver:
                raise AuthorizationError("No tienes permiso para cancelar este servicio")

            allowed_for_client = {"solicitado", "asignado", "conductor_llego"}
            allowed_for_driver = {"asignado", "conductor_llego"}
            allowed = allowed_for_client if is_client else allowed_for_driver
            if service.status not in allowed:
                raise InvalidStateTransitionError(
                    f"No se puede cancelar un servicio en estado '{service.status}'"
                )

            cancel_reason = (reason or ("client_cancelled" if is_client else "driver_cancelled")).strip()
            cancelled, hold_res = await self._cancel_service_with_hold_resolution(
                service=service,
                reason=cancel_reason,
                now=now,
            )
            if cancelled.assigned_driver_id:
                await self.mobility_repository.upsert_provider_availability(
                    driver_id=cancelled.assigned_driver_id,
                    status="online",
                )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        other_party = str(service.assigned_driver_id) if is_client else str(service.client_id)
        if other_party and other_party != "None":
            await self._notify_user(
                user_id=other_party,
                notification_type="service_cancelled",
                title="Servicio cancelado",
                body=f"El viaje fue cancelado ({cancel_reason}).",
                data={"service_id": service_id},
            )
        return {
            "service": self._serialize_service(cancelled),
            "hold_resolution": hold_res,
        }

    async def rate_service(
        self,
        *,
        service_id: str,
        rater_user_id: str,
        score: int,
        comment: str | None = None,
    ) -> dict[str, Any]:
        if score < 1 or score > 5:
            raise InvalidServiceRequestError("La calificación debe estar entre 1 y 5")
        service_uuid = self._parse_uuid(service_id)
        rater_uuid = self._parse_uuid(rater_user_id)

        try:
            service = await self.mobility_repository.get_service_by_id(service_id=service_uuid)
            if not service:
                raise ServiceNotFoundError("Servicio no encontrado")
            if service.status != "finalizado":
                raise InvalidStateTransitionError(
                    "Solo puedes calificar servicios finalizados"
                )
            if rater_uuid == service.client_id:
                target_uuid = service.assigned_driver_id
            elif service.assigned_driver_id and rater_uuid == service.assigned_driver_id:
                target_uuid = service.client_id
            else:
                raise AuthorizationError("Solo las partes del viaje pueden calificarse")

            if not target_uuid:
                raise InvalidServiceRequestError("No hay contraparte asignada para calificar")

            stmt_dup = select(Rating).where(
                Rating.service_id == service_uuid,
                Rating.from_user_id == rater_uuid,
                Rating.to_user_id == target_uuid,
            )
            existing = (await self.session.execute(stmt_dup)).scalar_one_or_none()
            if existing:
                return {
                    "rating_id": str(existing.id),
                    "service_id": str(service_uuid),
                    "score": existing.score,
                    "already_rated": True,
                }

            rating = Rating(
                service_id=service_uuid,
                from_user_id=rater_uuid,
                to_user_id=target_uuid,
                score=int(score),
                comment=comment.strip() if isinstance(comment, str) and comment.strip() else None,
            )
            self.session.add(rating)
            await self.session.flush()

            user_res = await self.session.execute(
                select(User).where(User.id == target_uuid).with_for_update()
            )
            target_user = user_res.scalar_one_or_none()
            if target_user:
                prev_count = int(target_user.total_ratings or 0)
                prev_avg = Decimal(str(target_user.rating_avg)) if target_user.rating_avg is not None else Decimal("5.00")
                if prev_count == 0:
                    new_avg = Decimal(str(score))
                else:
                    new_avg = ((prev_avg * prev_count) + Decimal(str(score))) / Decimal(str(prev_count + 1))
                target_user.total_ratings = prev_count + 1
                target_user.rating_avg = new_avg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return {
            "rating_id": str(rating.id),
            "service_id": str(service_uuid),
            "score": rating.score,
            "already_rated": False,
        }

    # ─────────────────────────── INTERNOS ────────────────────────────────────

    async def _issue_strike_inline(
        self, *, user_id: uuid.UUID, reason: str
    ) -> dict[str, Any]:
        """Emite un strike al usuario. Suspende la cuenta al llegar al umbral."""
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if not user:
            return {"error": "user_not_found"}

        new_strikes = (user.strikes or 0) + 1
        user.strikes = new_strikes

        was_banned = new_strikes >= STRIKE_AUTO_BAN_THRESHOLD
        if was_banned:
            user.is_active = False
            user.is_banned = True
            user.ban_reason = reason
            await self.session.execute(
                update(UserSession)
                .where(UserSession.user_id == user_id)
                .where(UserSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(timezone.utc))
            )

        await self.session.flush()
        log_event(
            logger,
            "trust.strike.issued_by_mobility",
            target_user_id=str(user_id),
            new_strikes=new_strikes,
            was_banned=was_banned,
            reason=reason,
        )
        return {"strikes": new_strikes, "was_banned": was_banned}

    async def _notify_admins_service_dispute(
        self,
        *,
        service_id: str,
        dispute_id: str,
        dispute_type: str,
    ) -> None:
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415
            from infrastructure.models.identity import Role, UserRole  # noqa: PLC0415

            stmt = (
                select(User.id)
                .join(UserRole, User.id == UserRole.user_id)
                .join(Role, UserRole.role_id == Role.id)
                .where(Role.name.in_(["admin", "admin_ops"]))
                .where(User.is_active.is_(True))
            )
            result = await self.session.execute(stmt)
            admin_ids = [str(row[0]) for row in result.all()]

            if admin_ids:
                type_label = "No Pago" if dispute_type == "no_pago" else "Completado Falso"
                notificator = NotificatorService(session=self.session)
                await notificator.notify_multi(
                    user_ids=admin_ids,
                    notification_type="new_service_dispute",
                    title=f"Disputa de Servicio — {type_label}",
                    body=(
                        f"Se abrió una disputa ({dispute_type}) para el servicio #{service_id[:8]}. "
                        "Requiere revisión."
                    ),
                    data={
                        "service_id": service_id,
                        "dispute_id": dispute_id,
                        "dispute_type": dispute_type,
                        "type": "service_dispute",
                    },
                )
        except Exception:
            pass

    async def _notify_admins_pending_release(self, *, service: Service) -> None:
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415
            from infrastructure.models.identity import Role, UserRole  # noqa: PLC0415

            stmt = (
                select(User.id)
                .join(UserRole, User.id == UserRole.user_id)
                .join(Role, UserRole.role_id == Role.id)
                .where(Role.name.in_(["admin", "admin_ops"]))
                .where(User.is_active.is_(True))
            )
            result = await self.session.execute(stmt)
            admin_ids = [str(row[0]) for row in result.all()]

            if admin_ids:
                notificator = NotificatorService(session=self.session)
                await notificator.notify_multi(
                    user_ids=admin_ids,
                    notification_type="pending_release_alert",
                    title="Alerta: Pago sin liberar",
                    body=(
                        f"El servicio #{str(service.id)[:8]} lleva más de "
                        f"{PENDING_RELEASE_ALERT_MINUTES} min en espera de confirmación de pago. "
                        "Conductor podría no estar siendo pagado."
                    ),
                    data={"service_id": str(service.id), "type": "pending_release_alert"},
                )
        except Exception:
            pass

    async def _notify_user(
        self,
        *,
        user_id: str | None,
        notification_type: str,
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        if not user_id:
            return
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415

            notificator = NotificatorService(session=self.session)
            await notificator.notify(
                user_id=user_id,
                notification_type=notification_type,
                title=title,
                body=body,
                data=data or {},
            )
        except Exception:
            pass

    async def _dispatch_next_assignment(
        self,
        *,
        service: Service,
        now: datetime | None = None,
    ) -> ServiceAssignment | None:
        if service.status != "solicitado":
            return None

        now = now or datetime.now(timezone.utc)
        existing_assignments = await self.mobility_repository.list_assignments_for_service(
            service_id=service.id
        )
        if any(
            assignment.status == "pendiente"
            and (assignment.expires_at is None or assignment.expires_at > now)
            for assignment in existing_assignments
        ):
            return None

        attempted_driver_ids = {assignment.driver_id for assignment in existing_assignments}
        if len(attempted_driver_ids) >= MAX_MATCH_RETRIES:
            return None

        available_drivers = await self.mobility_repository.find_available_drivers(
            limit=MATCH_CANDIDATE_POOL
        )
        ranked_candidates = await self.geo_service.rank_driver_candidates(
            available_drivers=available_drivers,
            pickup_lat=service.origin_lat,
            pickup_lng=service.origin_lon,
            excluded_driver_ids=attempted_driver_ids,
        )
        driver_by_id = {
            candidate.driver_id: candidate
            for candidate in available_drivers
            if candidate.driver_id not in attempted_driver_ids
        }
        selected_driver = None
        for ranked in ranked_candidates:
            candidate = driver_by_id.get(ranked["driver_id"])
            if candidate is not None:
                selected_driver = candidate
                break
        if selected_driver is None:
            selected_driver = self._select_best_driver(
                available_drivers=available_drivers,
                pickup_lat=service.origin_lat,
                pickup_lng=service.origin_lon,
                excluded_driver_ids=attempted_driver_ids,
            )
        if not selected_driver:
            return None

        return await self.mobility_repository.create_service_assignment(
            service_id=service.id,
            driver_id=selected_driver.driver_id,
            status="pendiente",
            expires_at=now + timedelta(seconds=ASSIGNMENT_TIMEOUT_SECONDS),
        )

    async def _count_service_attempts(self, *, service_id: uuid.UUID) -> int:
        assignments = await self.mobility_repository.list_assignments_for_service(
            service_id=service_id
        )
        return len({assignment.driver_id for assignment in assignments})

    async def _cancel_service_with_hold_resolution(
        self,
        *,
        service: Service,
        reason: str,
        now: datetime | None = None,
    ) -> tuple[Service, dict[str, Any]]:
        timestamp = now or datetime.now(timezone.utc)
        cancelled_service = await self.mobility_repository.update_service_status(
            service=service,
            status="cancelado",
            canceled_at=timestamp,
            cancellation_reason=reason,
        )
        hold_resolution = await self._resolve_hold_for_service(service=cancelled_service)
        return cancelled_service, hold_resolution

    async def _resolve_hold_for_service(self, *, service: Service) -> dict[str, Any]:
        try:
            active_hold = await self.wallet_service.get_active_hold_by_reference(
                user_id=str(service.client_id),
                reference_id=str(service.id),
                for_update=True,
            )
            if not active_hold:
                return {"status": "not_found", "hold": None}
            released_hold = await self.wallet_service.release_hold(
                user_id=str(service.client_id),
                hold_id=active_hold["hold_id"],
                auto_commit=False,
            )
            return {"status": "released", "hold": released_hold}
        except Exception as exc:
            return {"status": "error", "detail": str(exc)}

    @staticmethod
    def _select_best_driver(
        *,
        available_drivers: list[ProviderAvailability],
        pickup_lat: float,
        pickup_lng: float,
        excluded_driver_ids: set[uuid.UUID],
    ) -> ProviderAvailability | None:
        ranked_candidates: list[tuple[float, float, str, ProviderAvailability]] = []
        for candidate in available_drivers:
            if candidate.driver_id in excluded_driver_ids:
                continue
            distance_km = MobilityService._distance_km(
                lat1=pickup_lat,
                lon1=pickup_lng,
                lat2=candidate.current_lat,
                lon2=candidate.current_lon,
            )
            freshness_score = MobilityService._timestamp_or_zero(candidate.last_seen_at)
            ranked_candidates.append(
                (distance_km, -freshness_score, str(candidate.driver_id), candidate)
            )
        if not ranked_candidates:
            return None
        ranked_candidates.sort(key=lambda item: (item[0], item[1], item[2]))
        return ranked_candidates[0][3]

    @staticmethod
    def _compute_server_fare(
        *,
        pickup_lat: float,
        pickup_lng: float,
        dropoff_lat: float,
        dropoff_lng: float,
        route_distance_meters: int | None = None,
        route_duration_seconds: int | None = None,
    ) -> Decimal:
        """F-A1: tarifa autoritativa en el servidor.

        fare = max(MIN, (BASE + distance_km * PER_KM) * SURGE)

        Es la única fuente de verdad para el ``hold``. Sustituye al campo
        ``estimated_fare`` que enviaba el cliente — éste solo se conserva
        como señal advisoria para detectar discrepancias en logs.
        """
        distance_meters = route_distance_meters
        if distance_meters is None:
            distance_km = MobilityService._distance_km(
                lat1=pickup_lat,
                lon1=pickup_lng,
                lat2=dropoff_lat,
                lon2=dropoff_lng,
            )
            if distance_km == float("inf"):
                distance_km = 0.0
            distance_meters = int(round(distance_km * 1000))

        duration_seconds = route_duration_seconds
        if duration_seconds is None:
            duration_seconds = estimate_fallback_duration_seconds(distance_meters)

        return estimate_service_fare_usd(
            distance_meters=distance_meters,
            duration_seconds=duration_seconds,
            base_usd=FARE_BASE_USD,
            per_km_usd=FARE_PER_KM_USD,
            per_minute_usd=FARE_PER_MINUTE_USD,
            min_usd=FARE_MIN_USD,
            surge_multiplier=FARE_SURGE_MULTIPLIER,
        )

    @staticmethod
    def _distance_km(
        *,
        lat1: float,
        lon1: float,
        lat2: float | None,
        lon2: float | None,
    ) -> float:
        if lat2 is None or lon2 is None:
            return float("inf")
        earth_km = 6371.0
        lat1_rad, lon1_rad = radians(lat1), radians(lon1)
        lat2_rad, lon2_rad = radians(lat2), radians(lon2)
        d_lat = lat2_rad - lat1_rad
        d_lon = lon2_rad - lon1_rad
        a = sin(d_lat / 2) ** 2 + cos(lat1_rad) * cos(lat2_rad) * sin(d_lon / 2) ** 2
        c = 2 * atan2(sqrt(a), sqrt(max(0.0, 1 - a)))
        return earth_km * c

    @staticmethod
    def _timestamp_or_zero(value: datetime | None) -> float:
        if value is None:
            return 0.0
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc).timestamp()
        return value.timestamp()

    @staticmethod
    def _parse_uuid(raw_value: str) -> uuid.UUID:
        try:
            return uuid.UUID(str(raw_value))
        except (ValueError, TypeError) as exc:
            raise MobilityServiceError("Identificador inválido") from exc

    @staticmethod
    def _money(value: float | Decimal | int) -> Decimal:
        return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def _serialize_service(
        service: Service,
        *,
        full_precision: bool = True,
    ) -> dict[str, Any]:
        """PII-A7: ``full_precision=False`` recorta lat/lon a precisión de
        zona (~1 km). Usar en respuestas que vean usuarios fuera del
        servicio activo (admin, listados públicos, otros conductores).
        """
        if full_precision:
            pickup_lat, pickup_lon = service.origin_lat, service.origin_lon
            dropoff_lat, dropoff_lon = service.dest_lat, service.dest_lon
        else:
            pickup_lat = truncate_coordinate(service.origin_lat, PUBLIC_COORD_DECIMALS)
            pickup_lon = truncate_coordinate(service.origin_lon, PUBLIC_COORD_DECIMALS)
            dropoff_lat = truncate_coordinate(service.dest_lat, PUBLIC_COORD_DECIMALS)
            dropoff_lon = truncate_coordinate(service.dest_lon, PUBLIC_COORD_DECIMALS)
        return {
            "service_id": str(service.id),
            "service_type": "ride",
            "client_id": str(service.client_id),
            "driver_id": str(service.assigned_driver_id) if service.assigned_driver_id else None,
            "status": service.status,
            "pickup_lat": pickup_lat,
            "pickup_lng": pickup_lon,
            "dropoff_lat": dropoff_lat,
            "dropoff_lng": dropoff_lon,
            "pickup_address": getattr(service, "pickup_address", None),
            "dropoff_address": getattr(service, "dropoff_address", None),
            "pickup_place_id": getattr(service, "pickup_place_id", None),
            "dropoff_place_id": getattr(service, "dropoff_place_id", None),
            "pickup_reference": getattr(service, "pickup_reference", None),
            "dropoff_reference": getattr(service, "dropoff_reference", None),
            "coverage_zone_id": getattr(service, "coverage_zone_id", None),
            "route_distance_meters": getattr(service, "route_distance_meters", None),
            "route_duration_seconds": getattr(service, "route_duration_seconds", None),
            "route_provider": getattr(service, "route_provider", None),
            "pickup_pin_confirmed": getattr(service, "pickup_pin_confirmed", None),
            "dropoff_pin_confirmed": getattr(service, "dropoff_pin_confirmed", None),
            "estimated_fare": float(service.fare_estimate) if service.fare_estimate is not None else None,
            "fare": float(service.fare_final) if service.fare_final is not None else None,
            "created_at": service.created_at.isoformat() if service.created_at else None,
            "started_at": service.started_at.isoformat() if service.started_at else None,
            "completed_at": service.finished_at.isoformat() if service.finished_at else None,
            "cancellation_reason": getattr(service, "cancellation_reason", None),
            "client_arrival_confirmed": getattr(service, "client_arrival_confirmed", None),
            "driver_arrived_at": (
                getattr(service, "driver_arrived_at", None).isoformat()
                if getattr(service, "driver_arrived_at", None)
                else None
            ),
            "passenger_boarded_at": (
                getattr(service, "passenger_boarded_at", None).isoformat()
                if getattr(service, "passenger_boarded_at", None)
                else None
            ),
            "driver_completed_at": (
                getattr(service, "driver_completed_at", None).isoformat()
                if getattr(service, "driver_completed_at", None)
                else None
            ),
            "pending_release_since": (
                getattr(service, "pending_release_since", None).isoformat()
                if getattr(service, "pending_release_since", None)
                else None
            ),
        }

    @staticmethod
    def _serialize_service_dispute(dispute: ServiceDispute) -> dict[str, Any]:
        return {
            "dispute_id": str(dispute.id),
            "service_id": str(dispute.service_id),
            "complainant_id": str(dispute.complainant_id),
            "accused_id": str(dispute.accused_id),
            "dispute_type": dispute.dispute_type,
            "reason": dispute.reason,
            "status": dispute.status,
            "resolution": dispute.resolution,
            "resolved_at": dispute.resolved_at.isoformat() if dispute.resolved_at else None,
            "created_at": dispute.created_at.isoformat() if dispute.created_at else None,
            "updated_at": dispute.updated_at.isoformat() if dispute.updated_at else None,
        }

    @staticmethod
    def _serialize_assignment(assignment: ServiceAssignment) -> dict[str, Any]:
        return {
            "assignment_id": str(assignment.id),
            "service_id": str(assignment.service_id),
            "driver_id": str(assignment.driver_id),
            "status": assignment.status,
            "offered_at": assignment.offered_at.isoformat() if assignment.offered_at else None,
            "expires_at": assignment.expires_at.isoformat() if assignment.expires_at else None,
            "responded_at": assignment.responded_at.isoformat() if assignment.responded_at else None,
        }

    @staticmethod
    def _serialize_availability(
        availability: ProviderAvailability,
        *,
        full_precision: bool = False,
    ) -> dict[str, Any]:
        """PII-A7: por defecto se enmascara la ubicación del conductor a
        precisión de zona. Solo el propio conductor o el matching interno
        deben ver coordenadas exactas — un cliente que ve un conductor en
        ``online`` no necesita su edificio exacto.
        """
        if full_precision:
            lat, lon = availability.current_lat, availability.current_lon
        else:
            lat = truncate_coordinate(availability.current_lat, PUBLIC_COORD_DECIMALS)
            lon = truncate_coordinate(availability.current_lon, PUBLIC_COORD_DECIMALS)
        return {
            "driver_id": str(availability.driver_id),
            "status": availability.status,
            "current_lat": lat,
            "current_lon": lon,
            "last_seen_at": availability.last_seen_at.isoformat() if availability.last_seen_at else None,
        }
