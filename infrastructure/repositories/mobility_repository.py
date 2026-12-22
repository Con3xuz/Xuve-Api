from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.mobility import (
    ProviderAvailability,
    Rating,
    Service,
    ServiceAssignment,
    ServiceDispute,
)


class IllegalServiceTransitionError(Exception):
    """Raised when update_service_status detects a state transition that is
    not in the allowed graph (M-A2 — DB-level compare-and-swap).
    """


class DuplicateServiceDisputeError(Exception):
    """Raised when a second dispute is opened for the same service (M-A3).

    El UNIQUE constraint ``uq_service_disputes_service_id`` ya impide la
    duplicación a nivel de DB. Esta excepción traduce la IntegrityError a un
    error semántico legible para la capa de aplicación.
    """


# M-A2: máquina de estados aprobada. Para cada destino se listan los
# estados de origen aceptables (incluido el mismo destino, lo que permite
# updates idempotentes que solo tocan campos auxiliares).
_VALID_PRIOR_STATES: dict[str, set[str]] = {
    "asignado": {"solicitado", "asignado"},
    "conductor_llego": {"asignado", "conductor_llego"},
    "en_curso": {"conductor_llego", "en_curso"},
    "pending_release": {"en_curso", "pending_release"},
    "finalizado": {"pending_release", "en_disputa_cobro", "finalizado"},
    "en_disputa_cobro": {"pending_release", "en_disputa_cobro"},
    "cancelado": {
        "solicitado",
        "asignado",
        "conductor_llego",
        "en_curso",
        "cancelado",
    },
}


class MobilityRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_service(
        self,
        *,
        client_id: uuid.UUID,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
        fare_estimate: Decimal | None,
        status: str = "solicitado",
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
    ) -> Service:
        service = Service(
            client_id=client_id,
            origin_lat=origin_lat,
            origin_lon=origin_lon,
            dest_lat=dest_lat,
            dest_lon=dest_lon,
            fare_estimate=fare_estimate,
            status=status,
            pickup_address=pickup_address,
            dropoff_address=dropoff_address,
            pickup_place_id=pickup_place_id,
            dropoff_place_id=dropoff_place_id,
            pickup_reference=pickup_reference,
            dropoff_reference=dropoff_reference,
            coverage_zone_id=coverage_zone_id,
            route_distance_meters=route_distance_meters,
            route_duration_seconds=route_duration_seconds,
            route_provider=route_provider,
            pickup_pin_confirmed=pickup_pin_confirmed,
            dropoff_pin_confirmed=dropoff_pin_confirmed,
        )
        self.session.add(service)
        await self.session.flush()
        await self.session.refresh(service)
        return service

    async def get_service_by_id(
        self,
        *,
        service_id: uuid.UUID,
        for_update: bool = False,
    ) -> Service | None:
        stmt = select(Service).where(Service.id == service_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_active_services_for_client(self, *, client_id: uuid.UUID) -> list[Service]:
        stmt = (
            select(Service)
            .where(
                Service.client_id == client_id,
                Service.status.in_((
                    "solicitado", "asignado", "conductor_llego",
                    "en_curso", "pending_release", "en_disputa_cobro",
                )),
            )
            .order_by(Service.created_at.desc())
            .limit(50)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_service_history_for_client(self, *, client_id: uuid.UUID) -> list[Service]:
        stmt = (
            select(Service)
            .where(Service.client_id == client_id)
            .order_by(Service.created_at.desc())
            .limit(100)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_pending_assignments_for_driver(
        self, *, driver_id: uuid.UUID
    ) -> list[ServiceAssignment]:
        now = datetime.now(timezone.utc)
        stmt = (
            select(ServiceAssignment)
            .where(
                ServiceAssignment.driver_id == driver_id,
                ServiceAssignment.status == "pendiente",
                or_(
                    ServiceAssignment.expires_at.is_(None),
                    ServiceAssignment.expires_at > now,
                ),
            )
            .order_by(ServiceAssignment.created_at.desc())
            .limit(50)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert_provider_availability(
        self,
        *,
        driver_id: uuid.UUID,
        status: str,
        current_lat: float | None = None,
        current_lon: float | None = None,
    ) -> ProviderAvailability:
        stmt = select(ProviderAvailability).where(ProviderAvailability.driver_id == driver_id)
        result = await self.session.execute(stmt)
        record = result.scalar_one_or_none()
        now = datetime.now(timezone.utc)

        if record is None:
            record = ProviderAvailability(
                driver_id=driver_id,
                status=status,
                current_lat=current_lat,
                current_lon=current_lon,
                last_seen_at=now,
            )
            self.session.add(record)
            await self.session.flush()
            await self.session.refresh(record)
            return record

        record.status = status
        record.current_lat = current_lat
        record.current_lon = current_lon
        record.last_seen_at = now
        await self.session.flush()
        await self.session.refresh(record)
        return record

    async def find_available_drivers(self, *, limit: int = 10) -> list[ProviderAvailability]:
        # Exclude drivers who already have a pending assignment (truly idle = online + no pendiente)
        busy_subq = select(ServiceAssignment.driver_id).where(
            ServiceAssignment.status == "pendiente"
        )
        stmt = (
            select(ProviderAvailability)
            .where(
                ProviderAvailability.status == "online",
                ProviderAvailability.driver_id.not_in(busy_subq),
            )
            .order_by(ProviderAvailability.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def expire_stale_services(self, *, timeout_seconds: int = 60) -> list[Service]:
        """Mark 'solicitado' services older than timeout_seconds as 'cancelado' (sin conductor)."""
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds)
        stmt = (
            select(Service)
            .where(
                Service.status == "solicitado",
                Service.created_at <= cutoff,
            )
            .with_for_update(skip_locked=True)
        )
        result = await self.session.execute(stmt)
        stale = list(result.scalars().all())
        now = datetime.now(timezone.utc)
        for service in stale:
            service.status = "cancelado"
            service.canceled_at = now
            service.cancellation_reason = "timeout_sin_conductor"
        if stale:
            await self.session.flush()
        return stale

    async def expire_pending_assignments(
        self, *, timeout_seconds: int = 30
    ) -> list[ServiceAssignment]:
        """
        Expire pending assignment offers.
        Uses `expires_at` when available and falls back to offered age for legacy rows.
        """
        now = datetime.now(timezone.utc)
        fallback_cutoff = now - timedelta(seconds=timeout_seconds)
        stmt = (
            select(ServiceAssignment)
            .where(
                ServiceAssignment.status == "pendiente",
                or_(
                    ServiceAssignment.expires_at.is_not(None),
                    ServiceAssignment.offered_at <= fallback_cutoff,
                ),
                or_(
                    ServiceAssignment.expires_at.is_(None),
                    ServiceAssignment.expires_at <= now,
                ),
            )
            .with_for_update(skip_locked=True)
        )
        result = await self.session.execute(stmt)
        expired_assignments = list(result.scalars().all())
        for assignment in expired_assignments:
            assignment.status = "rechazado"
            assignment.responded_at = now
        if expired_assignments:
            await self.session.flush()
        return expired_assignments

    async def create_service_assignment(
        self,
        *,
        service_id: uuid.UUID,
        driver_id: uuid.UUID,
        status: str = "pendiente",
        expires_at: datetime | None = None,
    ) -> ServiceAssignment:
        assignment = ServiceAssignment(
            service_id=service_id,
            driver_id=driver_id,
            status=status,
            expires_at=expires_at,
        )
        self.session.add(assignment)
        await self.session.flush()
        await self.session.refresh(assignment)
        return assignment

    async def get_assignment_for_service_and_driver(
        self,
        *,
        service_id: uuid.UUID,
        driver_id: uuid.UUID,
        for_update: bool = False,
    ) -> ServiceAssignment | None:
        stmt = select(ServiceAssignment).where(
            ServiceAssignment.service_id == service_id,
            ServiceAssignment.driver_id == driver_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_assignment_by_id(
        self,
        *,
        assignment_id: uuid.UUID,
        for_update: bool = False,
    ) -> ServiceAssignment | None:
        stmt = select(ServiceAssignment).where(ServiceAssignment.id == assignment_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_assignments_for_service(self, *, service_id: uuid.UUID) -> list[ServiceAssignment]:
        stmt = (
            select(ServiceAssignment)
            .where(ServiceAssignment.service_id == service_id)
            .order_by(ServiceAssignment.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_assignment_status(
        self,
        *,
        assignment: ServiceAssignment,
        status: str,
        responded_at: datetime | None = None,
    ) -> ServiceAssignment:
        assignment.status = status
        assignment.responded_at = responded_at
        await self.session.flush()
        await self.session.refresh(assignment)
        return assignment

    async def accept_assignment_atomic(
        self,
        *,
        assignment_id: uuid.UUID,
        driver_id: uuid.UUID,
    ) -> bool:
        """Compare-and-swap accept: succeeds only if the row is still 'pendiente'.

        Returns True when this driver claimed the assignment, False otherwise
        (the row was already accepted/rejected by a concurrent transaction or
        belongs to a different driver). Eliminates the read-then-update race
        that allowed two drivers to accept the same service.
        """
        now = datetime.now(timezone.utc)
        result = await self.session.execute(
            update(ServiceAssignment)
            .where(ServiceAssignment.id == assignment_id)
            .where(ServiceAssignment.driver_id == driver_id)
            .where(ServiceAssignment.status == "pendiente")
            .values(status="aceptado", responded_at=now)
            .returning(ServiceAssignment.id)
        )
        await self.session.flush()
        return result.scalar_one_or_none() is not None

    async def reject_other_assignments(
        self,
        *,
        service_id: uuid.UUID,
        accepted_driver_id: uuid.UUID,
    ) -> int:
        """Bulk-reject competing pending assignments in a single atomic UPDATE.

        Returns the number of rows rejected. Replaces the previous list-then-loop
        implementation, which had both an N+1 cost and a window where a
        concurrent transaction could insert a new pending row between read and
        write.
        """
        now = datetime.now(timezone.utc)
        result = await self.session.execute(
            update(ServiceAssignment)
            .where(ServiceAssignment.service_id == service_id)
            .where(ServiceAssignment.driver_id != accepted_driver_id)
            .where(ServiceAssignment.status == "pendiente")
            .values(status="rechazado", responded_at=now)
        )
        await self.session.flush()
        return result.rowcount or 0

    async def update_service_status(
        self,
        *,
        service: Service,
        status: str,
        assigned_driver_id: uuid.UUID | None = None,
        fare_final: Decimal | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        canceled_at: datetime | None = None,
        cancellation_reason: str | None = None,
        driver_arrived_at: datetime | None = None,
        passenger_boarded_at: datetime | None = None,
        driver_completed_at: datetime | None = None,
        pending_release_since: datetime | None = None,
        pending_release_alerted: bool | None = None,
    ) -> Service:
        # M-A2: la transición se valida a nivel DB con un UPDATE … WHERE
        # status IN (estados_legales) RETURNING id. Si nadie responde, otro
        # proceso ya cambió el estado o la transición es ilegal.
        valid_from = _VALID_PRIOR_STATES.get(status)
        if valid_from is None:
            raise IllegalServiceTransitionError(
                f"Estado destino '{status}' no permitido"
            )

        setters: dict[str, object] = {"status": status}
        if assigned_driver_id is not None:
            setters["assigned_driver_id"] = assigned_driver_id
        if fare_final is not None:
            setters["fare_final"] = fare_final
        if started_at is not None:
            setters["started_at"] = started_at
        if finished_at is not None:
            setters["finished_at"] = finished_at
        if canceled_at is not None:
            setters["canceled_at"] = canceled_at
        if cancellation_reason is not None:
            setters["cancellation_reason"] = cancellation_reason
        if driver_arrived_at is not None:
            setters["driver_arrived_at"] = driver_arrived_at
        if passenger_boarded_at is not None:
            setters["passenger_boarded_at"] = passenger_boarded_at
            setters["client_arrival_confirmed"] = True
        if driver_completed_at is not None:
            setters["driver_completed_at"] = driver_completed_at
        if pending_release_since is not None:
            setters["pending_release_since"] = pending_release_since
        if pending_release_alerted is not None:
            setters["pending_release_alerted"] = pending_release_alerted

        # M-A6: bump explícito de version para mantener el invariante de
        # optimistic locking aún cuando el UPDATE es por SQL crudo (la ORM
        # no maneja version_id_col en sentencias bulk).
        setters["version"] = Service.version + 1
        result = await self.session.execute(
            update(Service)
            .where(Service.id == service.id)
            .where(Service.status.in_(list(valid_from)))
            .values(**setters)
            .returning(Service.id)
        )
        if result.scalar_one_or_none() is None:
            raise IllegalServiceTransitionError(
                f"Transición ilegal: '{service.status}' → '{status}'"
            )
        await self.session.flush()
        await self.session.refresh(service)
        return service

    # ──────────────────────────── SERVICE DISPUTES ───────────────────────────

    async def create_service_dispute(
        self,
        *,
        service_id: uuid.UUID,
        complainant_id: uuid.UUID,
        accused_id: uuid.UUID,
        dispute_type: str,
        reason: str,
    ) -> ServiceDispute:
        # M-A3: el UNIQUE constraint en service_id impide que dos disputas
        # carrera puedan persistirse para el mismo servicio. Atrapamos la
        # IntegrityError y la traducimos a una excepción semántica.
        dispute = ServiceDispute(
            service_id=service_id,
            complainant_id=complainant_id,
            accused_id=accused_id,
            dispute_type=dispute_type,
            reason=reason,
        )
        self.session.add(dispute)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            await self.session.rollback()
            raise DuplicateServiceDisputeError(
                "Ya existe una disputa para este servicio"
            ) from exc
        await self.session.refresh(dispute)
        return dispute


    async def get_service_dispute_by_id(
        self,
        *,
        dispute_id: uuid.UUID,
        for_update: bool = False,
    ) -> ServiceDispute | None:
        stmt = select(ServiceDispute).where(ServiceDispute.id == dispute_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_service_dispute_by_service_id(
        self,
        *,
        service_id: uuid.UUID,
        for_update: bool = False,
    ) -> ServiceDispute | None:
        stmt = select(ServiceDispute).where(ServiceDispute.service_id == service_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update_service_dispute(
        self,
        *,
        dispute: ServiceDispute,
        status: str,
        resolution: str | None = None,
        resolved_at: datetime | None = None,
    ) -> ServiceDispute:
        dispute.status = status
        if resolution is not None:
            dispute.resolution = resolution
        if resolved_at is not None:
            dispute.resolved_at = resolved_at
        await self.session.flush()
        await self.session.refresh(dispute)
        return dispute

    async def list_service_disputes(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[ServiceDispute]:
        stmt = select(ServiceDispute)
        if status:
            stmt = stmt.where(ServiceDispute.status == status)
        stmt = stmt.order_by(ServiceDispute.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_stale_pending_release_services(
        self, *, alert_after_minutes: int = 30
    ) -> list[Service]:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=alert_after_minutes)
        stmt = (
            select(Service)
            .where(
                Service.status == "pending_release",
                Service.pending_release_since.is_not(None),
                Service.pending_release_since <= cutoff,
                Service.pending_release_alerted.is_(False),
            )
            .with_for_update(skip_locked=True)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def has_unrated_finalizado_service(self, *, client_id: uuid.UUID) -> bool:
        """Devuelve True si el cliente tiene algún servicio finalizado sin calificar."""
        stmt = (
            select(Service.id)
            .outerjoin(
                Rating,
                (Rating.service_id == Service.id) & (Rating.from_user_id == client_id),
            )
            .where(
                Service.client_id == client_id,
                Service.status == "finalizado",
                Rating.id.is_(None),
            )
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None
