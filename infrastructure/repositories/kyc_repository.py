from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from infrastructure.models.identity import Role, User, UserRole
from infrastructure.models.kyc import KYCDocument, KYCRequest, KYCReview


class KYCRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_active_request_for_user(self, *, user_id: uuid.UUID) -> KYCRequest | None:
        stmt = (
            select(KYCRequest)
            .where(
                KYCRequest.user_id == user_id,
                KYCRequest.status.in_(("pendiente", "en_revision")),
            )
            .order_by(KYCRequest.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_request(
        self,
        *,
        user_id: uuid.UUID,
        status: str = "pendiente",
        submitted_at: datetime | None = None,
        notes: str | None = None,
    ) -> KYCRequest:
        request = KYCRequest(
            user_id=user_id,
            status=status,
            submitted_at=submitted_at or datetime.utcnow(),
            notes=notes,
        )
        self.session.add(request)
        await self.session.flush()
        await self.session.refresh(request)
        return request

    async def get_request_by_id(
        self,
        *,
        kyc_request_id: uuid.UUID,
        for_update: bool = False,
        include_documents: bool = True,
        include_reviews: bool = True,
    ) -> KYCRequest | None:
        stmt = select(KYCRequest).where(KYCRequest.id == kyc_request_id)
        if include_documents:
            stmt = stmt.options(selectinload(KYCRequest.documents))
        if include_reviews:
            stmt = stmt.options(selectinload(KYCRequest.reviews))
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_latest_request_for_user(
        self,
        *,
        user_id: uuid.UUID,
        include_documents: bool = True,
        include_reviews: bool = True,
    ) -> KYCRequest | None:
        stmt = (
            select(KYCRequest)
            .where(KYCRequest.user_id == user_id)
            .order_by(KYCRequest.created_at.desc())
            .limit(1)
        )
        if include_documents:
            stmt = stmt.options(selectinload(KYCRequest.documents))
        if include_reviews:
            stmt = stmt.options(selectinload(KYCRequest.reviews))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_requests(
        self,
        *,
        statuses: list[str] | None = None,
        limit: int = 100,
    ) -> list[KYCRequest]:
        stmt = select(KYCRequest).order_by(KYCRequest.created_at.desc()).limit(limit)
        if statuses:
            stmt = stmt.where(KYCRequest.status.in_(tuple(statuses)))
        stmt = stmt.options(
            selectinload(KYCRequest.documents),
            selectinload(KYCRequest.reviews),
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_request(
        self,
        *,
        request: KYCRequest,
        status: str | None = None,
        resolved_at: datetime | None = None,
        notes: str | None = None,
    ) -> KYCRequest:
        if status is not None:
            request.status = status
        request.resolved_at = resolved_at
        if notes is not None:
            request.notes = notes
        await self.session.flush()
        await self.session.refresh(request)
        return request

    async def create_document(
        self,
        *,
        kyc_request_id: uuid.UUID,
        document_type: str,
        document_url: str,
        status: str = "pendiente",
        rejection_reason: str | None = None,
    ) -> KYCDocument:
        document = KYCDocument(
            kyc_request_id=kyc_request_id,
            document_type=document_type,
            document_url=document_url,
            status=status,
            rejection_reason=rejection_reason,
        )
        self.session.add(document)
        await self.session.flush()
        await self.session.refresh(document)
        return document

    async def list_documents_for_request(self, *, kyc_request_id: uuid.UUID) -> list[KYCDocument]:
        stmt = (
            select(KYCDocument)
            .where(KYCDocument.kyc_request_id == kyc_request_id)
            .order_by(KYCDocument.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_documents_status(
        self,
        *,
        kyc_request_id: uuid.UUID,
        status: str,
        rejection_reason: str | None = None,
    ) -> None:
        documents = await self.list_documents_for_request(kyc_request_id=kyc_request_id)
        for document in documents:
            document.status = status
            document.rejection_reason = rejection_reason
        await self.session.flush()

    async def create_review(
        self,
        *,
        kyc_request_id: uuid.UUID,
        reviewer_user_id: uuid.UUID,
        decision: str,
        comments: str | None = None,
    ) -> KYCReview:
        review = KYCReview(
            kyc_request_id=kyc_request_id,
            reviewer_user_id=reviewer_user_id,
            decision=decision,
            comments=comments,
        )
        self.session.add(review)
        await self.session.flush()
        await self.session.refresh(review)
        return review

    async def list_reviews_for_request(self, *, kyc_request_id: uuid.UUID) -> list[KYCReview]:
        stmt = (
            select(KYCReview)
            .where(KYCReview.kyc_request_id == kyc_request_id)
            .order_by(KYCReview.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_user_by_id(self, *, user_id: uuid.UUID) -> User | None:
        result = await self.session.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_role_by_name(self, *, name: str) -> Role | None:
        result = await self.session.execute(select(Role).where(Role.name == name))
        return result.scalar_one_or_none()

    async def create_role(self, *, name: str, description: str | None = None) -> Role:
        role = Role(name=name, description=description)
        self.session.add(role)
        await self.session.flush()
        await self.session.refresh(role)
        return role

    async def replace_user_roles(self, *, user_id: uuid.UUID, role_id: uuid.UUID) -> UserRole:
        await self.session.execute(delete(UserRole).where(UserRole.user_id == user_id))
        user_role = UserRole(user_id=user_id, role_id=role_id)
        self.session.add(user_role)
        await self.session.flush()
        await self.session.refresh(user_role)
        return user_role
