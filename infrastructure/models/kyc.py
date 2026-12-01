import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from infrastructure.database import Base


class KYCRequest(Base):
    __tablename__ = "kyc_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pendiente', 'en_revision', 'aprobado', 'rechazado')",
            name="ck_kyc_requests_status",
        ),
        Index("ix_kyc_requests_status", "status"),
        Index("ix_kyc_requests_user_id", "user_id"),
        Index("ix_kyc_requests_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'pendiente'"),
    )
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped["User"] = relationship(back_populates="kyc_requests")
    documents: Mapped[list["KYCDocument"]] = relationship(
        back_populates="kyc_request",
        cascade="all, delete-orphan",
    )
    reviews: Mapped[list["KYCReview"]] = relationship(
        back_populates="kyc_request",
        cascade="all, delete-orphan",
    )


class KYCDocument(Base):
    __tablename__ = "kyc_documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pendiente', 'en_revision', 'aprobado', 'rechazado')",
            name="ck_kyc_documents_status",
        ),
        Index("ix_kyc_documents_kyc_request_id", "kyc_request_id"),
        Index("ix_kyc_documents_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    kyc_request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kyc_requests.id", ondelete="CASCADE"),
        nullable=False,
    )
    document_type: Mapped[str] = mapped_column(String(80), nullable=False)
    document_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'pendiente'"),
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    kyc_request: Mapped["KYCRequest"] = relationship(back_populates="documents")


class KYCReview(Base):
    __tablename__ = "kyc_reviews"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('en_revision', 'aprobado', 'rechazado')",
            name="ck_kyc_reviews_decision",
        ),
        Index("ix_kyc_reviews_kyc_request_id", "kyc_request_id"),
        Index("ix_kyc_reviews_reviewer_user_id", "reviewer_user_id"),
        Index("ix_kyc_reviews_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    kyc_request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kyc_requests.id", ondelete="CASCADE"),
        nullable=False,
    )
    reviewer_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    comments: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    kyc_request: Mapped["KYCRequest"] = relationship(back_populates="reviews")
