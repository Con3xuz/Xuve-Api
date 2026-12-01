from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.communication import (
    Conversation,
    ConversationParticipant,
    Message,
    Notification,
)


class CommunicationRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_conversation(
        self,
        *,
        service_id: uuid.UUID | None,
        order_id: uuid.UUID | None,
        title: str | None = None,
        is_active: bool = True,
    ) -> Conversation:
        conversation = Conversation(
            service_id=service_id,
            order_id=order_id,
            title=title,
            is_active=is_active,
        )
        self.session.add(conversation)
        await self.session.flush()
        await self.session.refresh(conversation)
        return conversation

    async def get_conversation_by_id(
        self,
        *,
        conversation_id: uuid.UUID,
        for_update: bool = False,
    ) -> Conversation | None:
        stmt = select(Conversation).where(Conversation.id == conversation_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_conversation_by_context(
        self,
        *,
        service_id: uuid.UUID | None = None,
        order_id: uuid.UUID | None = None,
        for_update: bool = False,
    ) -> Conversation | None:
        if service_id is None and order_id is None:
            return None

        stmt = select(Conversation)
        if service_id is not None:
            stmt = stmt.where(Conversation.service_id == service_id)
        if order_id is not None:
            stmt = stmt.where(Conversation.order_id == order_id)
        stmt = stmt.order_by(Conversation.created_at.desc()).limit(1)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_conversations_for_user(
        self,
        *,
        user_id: uuid.UUID,
        limit: int = 50,
    ) -> list[Conversation]:
        stmt = (
            select(Conversation)
            .join(
                ConversationParticipant,
                ConversationParticipant.conversation_id == Conversation.id,
            )
            .where(ConversationParticipant.user_id == user_id)
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().unique().all())

    async def add_participant(
        self,
        *,
        conversation_id: uuid.UUID,
        user_id: uuid.UUID,
        participant_role: str | None = None,
    ) -> ConversationParticipant:
        existing_stmt = select(ConversationParticipant).where(
            ConversationParticipant.conversation_id == conversation_id,
            ConversationParticipant.user_id == user_id,
        )
        existing_result = await self.session.execute(existing_stmt)
        existing = existing_result.scalar_one_or_none()
        if existing:
            return existing

        participant = ConversationParticipant(
            conversation_id=conversation_id,
            user_id=user_id,
            participant_role=participant_role,
        )
        self.session.add(participant)
        await self.session.flush()
        await self.session.refresh(participant)
        return participant

    async def list_participants(
        self,
        *,
        conversation_id: uuid.UUID,
    ) -> list[ConversationParticipant]:
        stmt = (
            select(ConversationParticipant)
            .where(ConversationParticipant.conversation_id == conversation_id)
            .order_by(ConversationParticipant.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def is_participant(
        self,
        *,
        conversation_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        stmt = (
            select(ConversationParticipant.id)
            .where(
                ConversationParticipant.conversation_id == conversation_id,
                ConversationParticipant.user_id == user_id,
            )
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def touch_conversation(self, *, conversation: Conversation) -> Conversation:
        conversation.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        await self.session.refresh(conversation)
        return conversation

    async def create_message(
        self,
        *,
        conversation_id: uuid.UUID,
        sender_user_id: uuid.UUID,
        body: str,
        message_type: str = "text",
    ) -> Message:
        message = Message(
            conversation_id=conversation_id,
            sender_user_id=sender_user_id,
            body=body,
            message_type=message_type,
        )
        self.session.add(message)
        await self.session.flush()
        await self.session.refresh(message)
        return message

    async def list_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        limit: int = 100,
        since: datetime | None = None,
        before: tuple[datetime, uuid.UUID] | None = None,
    ) -> list[Message]:
        stmt = select(Message).where(Message.conversation_id == conversation_id)
        if since is not None:
            stmt = stmt.where(Message.created_at > since)
        if before is not None:
            # S-A3: keyset pagination — devuelve mensajes anteriores al
            # cursor en orden descendente. Usa el par (created_at, id)
            # para garantizar orden total incluso con timestamps duplicados.
            cursor_at, cursor_id = before
            stmt = stmt.where(
                or_(
                    Message.created_at < cursor_at,
                    and_(
                        Message.created_at == cursor_at,
                        Message.id < cursor_id,
                    ),
                )
            ).order_by(Message.created_at.desc(), Message.id.desc())
        else:
            stmt = stmt.order_by(Message.created_at.asc())
        stmt = stmt.limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_last_read(
        self,
        *,
        conversation_id: uuid.UUID,
        user_id: uuid.UUID,
        read_at: datetime,
    ) -> None:
        stmt = select(ConversationParticipant).where(
            ConversationParticipant.conversation_id == conversation_id,
            ConversationParticipant.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        participant = result.scalar_one_or_none()
        if participant:
            participant.last_read_at = read_at
            await self.session.flush()

    async def count_unread_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> int:
        stmt_p = select(ConversationParticipant.last_read_at).where(
            ConversationParticipant.conversation_id == conversation_id,
            ConversationParticipant.user_id == user_id,
        )
        result_p = await self.session.execute(stmt_p)
        last_read_at = result_p.scalar_one_or_none()

        stmt_m = select(func.count()).select_from(Message).where(
            Message.conversation_id == conversation_id,
            Message.sender_user_id != user_id,
        )
        if last_read_at is not None:
            stmt_m = stmt_m.where(Message.created_at > last_read_at)
        result_m = await self.session.execute(stmt_m)
        return result_m.scalar_one() or 0

    async def create_notification(
        self,
        *,
        user_id: uuid.UUID,
        notification_type: str,
        title: str,
        body: str,
        status: str = "unread",
    ) -> Notification:
        notification = Notification(
            user_id=user_id,
            notification_type=notification_type,
            title=title,
            body=body,
            status=status,
        )
        self.session.add(notification)
        await self.session.flush()
        await self.session.refresh(notification)
        return notification
