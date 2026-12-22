import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from infrastructure.database import Base


class OrderRating(Base):
    """Valoración mútua entre las partes de un pedido de mercado."""

    __tablename__ = "order_ratings"
    __table_args__ = (
        CheckConstraint("score >= 1 AND score <= 5", name="ck_order_ratings_score_range"),
        UniqueConstraint("order_id", "rater_id", name="uq_order_ratings_order_rater"),
        Index("ix_order_ratings_order_id", "order_id"),
        Index("ix_order_ratings_rater_id", "rater_id"),
        Index("ix_order_ratings_rated_id", "rated_id"),
        Index("ix_order_ratings_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    rater_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    rated_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    # El comentario es anónimo en el detalle público; solo visible al admin.
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Dispute(Base):
    """Disputa levantada por el cliente cuando pagó pero no recibió el pedido."""

    __tablename__ = "disputes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('abierta','en_revision','resuelta','cerrada')",
            name="ck_disputes_status",
        ),
        UniqueConstraint("order_id", name="uq_disputes_order_id"),
        Index("ix_disputes_order_id", "order_id"),
        Index("ix_disputes_complainant_id", "complainant_id"),
        Index("ix_disputes_status", "status"),
        Index("ix_disputes_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    complainant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'abierta'")
    )
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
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
