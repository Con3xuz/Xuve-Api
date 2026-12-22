import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from infrastructure.database import Base


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        CheckConstraint(
            "status IN ("
            "'solicitado','asignado','conductor_llego','en_curso',"
            "'pending_release','en_disputa_cobro','finalizado','cancelado'"
            ")",
            name="ck_services_status",
        ),
        CheckConstraint(
            "origin_lat >= -90 AND origin_lat <= 90",
            name="ck_services_origin_lat_range",
        ),
        CheckConstraint(
            "origin_lon >= -180 AND origin_lon <= 180",
            name="ck_services_origin_lon_range",
        ),
        CheckConstraint(
            "dest_lat >= -90 AND dest_lat <= 90",
            name="ck_services_dest_lat_range",
        ),
        CheckConstraint(
            "dest_lon >= -180 AND dest_lon <= 180",
            name="ck_services_dest_lon_range",
        ),
        CheckConstraint(
            "route_distance_meters IS NULL OR route_distance_meters >= 0",
            name="ck_services_route_distance_non_negative",
        ),
        CheckConstraint(
            "route_duration_seconds IS NULL OR route_duration_seconds >= 0",
            name="ck_services_route_duration_non_negative",
        ),
        Index("ix_services_coverage_zone_id", "coverage_zone_id"),
        Index("ix_services_status_client_created_at", "status", "client_id", "created_at"),
        Index("ix_services_assigned_driver_id_status", "assigned_driver_id", "status"),
        Index("ix_services_client_id_created_at", "client_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    client_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    assigned_driver_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'solicitado'")
    )
    origin_lat: Mapped[float] = mapped_column(Float, nullable=False)
    origin_lon: Mapped[float] = mapped_column(Float, nullable=False)
    dest_lat: Mapped[float] = mapped_column(Float, nullable=False)
    dest_lon: Mapped[float] = mapped_column(Float, nullable=False)
    pickup_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    dropoff_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    pickup_place_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    dropoff_place_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    pickup_reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    dropoff_reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    coverage_zone_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    route_distance_meters: Mapped[int | None] = mapped_column(Integer, nullable=True)
    route_duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    route_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pickup_pin_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    dropoff_pin_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    fare_estimate: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fare_final: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancellation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Doble validación taxi: conductor llega → cliente aborda
    client_arrival_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    driver_arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    passenger_boarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Protección al prestador: pending_release
    driver_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_release_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_release_alerted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # M-A6: optimistic locking — toda escritura sobre Service debe incluir
    # WHERE version = :version, evitando que dos transacciones concurrentes
    # se pisen aunque ambas hayan leído el mismo snapshot.
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    __mapper_args__ = {
        "version_id_col": version,
    }

    assignments: Mapped[list["ServiceAssignment"]] = relationship(
        back_populates="service",
        cascade="all, delete-orphan",
    )
    ratings: Mapped[list["Rating"]] = relationship(
        back_populates="service",
        cascade="all, delete-orphan",
    )
    disputes: Mapped[list["ServiceDispute"]] = relationship(
        back_populates="service",
        cascade="all, delete-orphan",
    )


class ServiceAssignment(Base):
    __tablename__ = "service_assignments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pendiente', 'aceptado', 'rechazado')",
            name="ck_service_assignments_status",
        ),
        UniqueConstraint("service_id", "driver_id", name="uq_service_assignments_service_driver"),
        Index("ix_service_assignments_driver_id_status", "driver_id", "status"),
        Index("ix_service_assignments_service_id", "service_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
    )
    driver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'pendiente'")
    )
    offered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    service: Mapped["Service"] = relationship(back_populates="assignments")


class ProviderAvailability(Base):
    __tablename__ = "provider_availability"
    __table_args__ = (
        CheckConstraint(
            "status IN ('online', 'offline', 'ocupado')",
            name="ck_provider_availability_status",
        ),
        UniqueConstraint("driver_id", name="uq_provider_availability_driver_id"),
        Index("ix_provider_availability_status", "status"),
        Index("ix_provider_availability_updated_at", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    driver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'offline'")
    )
    current_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    current_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class Rating(Base):
    __tablename__ = "ratings"
    __table_args__ = (
        CheckConstraint("score >= 1 AND score <= 5", name="ck_ratings_score_range"),
        UniqueConstraint("service_id", "from_user_id", "to_user_id", name="uq_ratings_unique_pair"),
        Index("ix_ratings_service_id", "service_id"),
        Index("ix_ratings_from_user_id", "from_user_id"),
        Index("ix_ratings_to_user_id", "to_user_id"),
        Index("ix_ratings_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
    )
    from_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    to_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    service: Mapped["Service"] = relationship(back_populates="ratings")


class ServiceDispute(Base):
    """Disputa de cobro levantada por el conductor o impugnación del cliente."""

    __tablename__ = "service_disputes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('abierta','en_revision','resuelta','cerrada')",
            name="ck_service_disputes_status",
        ),
        CheckConstraint(
            "dispute_type IN ('no_pago','completado_falso')",
            name="ck_service_disputes_type",
        ),
        UniqueConstraint("service_id", name="uq_service_disputes_service_id"),
        Index("ix_service_disputes_service_id", "service_id"),
        Index("ix_service_disputes_complainant_id", "complainant_id"),
        Index("ix_service_disputes_accused_id", "accused_id"),
        Index("ix_service_disputes_status", "status"),
        Index("ix_service_disputes_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("services.id", ondelete="RESTRICT"),
        nullable=False,
    )
    complainant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    accused_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # no_pago: conductor reclama que cliente no liberó el pago
    # completado_falso: cliente impugna que el conductor no llegó al destino
    dispute_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'abierta'")
    )
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    service: Mapped["Service"] = relationship(back_populates="disputes")
