from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.trust import Dispute, OrderRating


class TrustRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_order_rating(
        self,
        *,
        order_id: uuid.UUID,
        rater_id: uuid.UUID,
        rated_id: uuid.UUID,
        score: int,
        comment: str | None,
    ) -> OrderRating:
        rating = OrderRating(
            order_id=order_id,
            rater_id=rater_id,
            rated_id=rated_id,
            score=score,
            comment=comment,
        )
        self.session.add(rating)
        await self.session.flush()
        await self.session.refresh(rating)
        return rating

    async def get_rating_for_order_by_rater(
        self,
        *,
        order_id: uuid.UUID,
        rater_id: uuid.UUID,
    ) -> OrderRating | None:
        stmt = select(OrderRating).where(
            OrderRating.order_id == order_id,
            OrderRating.rater_id == rater_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_ratings_for_order(self, *, order_id: uuid.UUID) -> list[OrderRating]:
        stmt = (
            select(OrderRating)
            .where(OrderRating.order_id == order_id)
            .order_by(OrderRating.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_avg_rating_for_user(
        self, *, rated_id: uuid.UUID
    ) -> tuple[Decimal, int]:
        stmt = select(
            func.avg(OrderRating.score), func.count(OrderRating.id)
        ).where(OrderRating.rated_id == rated_id)
        result = await self.session.execute(stmt)
        row = result.one()
        avg = (
            Decimal(str(row[0])).quantize(Decimal("0.01"))
            if row[0] is not None
            else Decimal("0.00")
        )
        count = int(row[1]) if row[1] else 0
        return avg, count

    async def create_dispute(
        self,
        *,
        order_id: uuid.UUID,
        complainant_id: uuid.UUID,
        reason: str,
    ) -> Dispute:
        dispute = Dispute(
            order_id=order_id,
            complainant_id=complainant_id,
            reason=reason,
        )
        self.session.add(dispute)
        await self.session.flush()
        await self.session.refresh(dispute)
        return dispute

    async def get_dispute_by_order(
        self, *, order_id: uuid.UUID, for_update: bool = False
    ) -> Dispute | None:
        stmt = select(Dispute).where(Dispute.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_dispute_by_id(
        self, *, dispute_id: uuid.UUID, for_update: bool = False
    ) -> Dispute | None:
        stmt = select(Dispute).where(Dispute.id == dispute_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_disputes(
        self, *, status: str | None = None, limit: int = 50
    ) -> list[Dispute]:
        stmt = select(Dispute).order_by(Dispute.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(Dispute.status == status)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_dispute(
        self,
        *,
        dispute: Dispute,
        status: str,
        resolution: str | None = None,
        resolved_at: datetime | None = None,
    ) -> Dispute:
        dispute.status = status
        if resolution is not None:
            dispute.resolution = resolution
        if resolved_at is not None:
            dispute.resolved_at = resolved_at
        await self.session.flush()
        await self.session.refresh(dispute)
        return dispute
