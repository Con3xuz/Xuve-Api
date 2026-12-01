from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.communication import (
    Conversation,
    ConversationParticipant,
    Message,
)
from infrastructure.models.market import DeliveryAssignment, Order, Store
from infrastructure.models.mobility import Service
from infrastructure.repositories.communication_repository import CommunicationRepository
from utils.security_validation import normalize_text

MESSAGE_MAX_LENGTH = 1000
ACTIVE_DELIVERY_ASSIGNMENT_STATUSES = ("aceptado", "recogida", "entregada")


class CommunicationServiceError(Exception):
    """Base communication service exception."""


class InvalidConversationContextError(CommunicationServiceError):
    pass


class ConversationNotFoundError(CommunicationServiceError):
    pass


class ConversationAccessError(CommunicationServiceError):
    pass


class InvalidMessageError(CommunicationServiceError):
    pass


class CommunicationService:
    def __init__(
        self,
        session: AsyncSession,
        communication_repository: CommunicationRepository,
    ):
        self.session = session
        self.communication_repository = communication_repository

    async def start_conversation(
        self,
        *,
        starter_user_id: str,
        participant_user_ids: list[str] | None = None,
        service_id: str | None = None,
        order_id: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        starter_uuid = self._parse_uuid(starter_user_id)
        service_uuid = self._parse_optional_uuid(service_id)
        order_uuid = self._parse_optional_uuid(order_id)

        if service_uuid is None and order_uuid is None:
            raise InvalidConversationContextError(
                "La conversación debe estar vinculada a service_id u order_id"
            )

        _ = participant_user_ids
        authorized_participants = await self._resolve_context_authorized_users(
            service_uuid=service_uuid,
            order_uuid=order_uuid,
        )
        if starter_uuid not in authorized_participants:
            raise ConversationAccessError(
                "Not authorized to join this conversation context"
            )

        participant_uuids: list[uuid.UUID] = [starter_uuid]
        for participant_uuid in authorized_participants:
            if participant_uuid not in participant_uuids:
                participant_uuids.append(participant_uuid)

        try:
            conversation = await self.communication_repository.get_conversation_by_context(
                service_id=service_uuid,
                order_id=order_uuid,
                for_update=True,
            )
            existing = conversation is not None
            if conversation is None:
                conversation = await self.communication_repository.create_conversation(
                    service_id=service_uuid,
                    order_id=order_uuid,
                    title=title,
                )

            for participant_uuid in participant_uuids:
                await self.communication_repository.add_participant(
                    conversation_id=conversation.id,
                    user_id=participant_uuid,
                )
            participants = await self.communication_repository.list_participants(
                conversation_id=conversation.id
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return {
            "existing": existing,
            "conversation": self._serialize_conversation(
                conversation=conversation,
                participants=participants,
            ),
        }

    async def send_message(
        self,
        *,
        conversation_id: str,
        sender_user_id: str,
        content: str,
        message_type: str = "text",
    ) -> dict[str, Any]:
        conversation_uuid = self._parse_uuid(conversation_id)
        sender_uuid = self._parse_uuid(sender_user_id)
        body = self._sanitize_message_content(content)

        try:
            conversation = await self.communication_repository.get_conversation_by_id(
                conversation_id=conversation_uuid,
                for_update=True,
            )
            if not conversation:
                raise ConversationNotFoundError("Conversación no encontrada")

            is_participant = await self.communication_repository.is_participant(
                conversation_id=conversation.id,
                user_id=sender_uuid,
            )
            if not is_participant:
                raise ConversationAccessError("No tienes acceso a esta conversación")

            message = await self.communication_repository.create_message(
                conversation_id=conversation.id,
                sender_user_id=sender_uuid,
                body=body,
                message_type=message_type,
            )
            await self.communication_repository.touch_conversation(conversation=conversation)

            participants = await self.communication_repository.list_participants(
                conversation_id=conversation.id
            )
            non_sender_ids: list[str] = []
            for participant in participants:
                if participant.user_id == sender_uuid:
                    continue
                await self.communication_repository.create_notification(
                    user_id=participant.user_id,
                    notification_type="chat_message",
                    title="Nuevo mensaje",
                    body=body[:255],
                )
                non_sender_ids.append(str(participant.user_id))

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        serialized = self._serialize_message(message)

        # ── Real-time broadcast post-commit ───────────────────────────────
        # Import here to avoid circular imports at module load time.
        from realtime.connection_manager import manager  # noqa: PLC0415
        from datetime import datetime, timezone  # noqa: PLC0415

        ws_payload = {
            "event": "new_message",
            **serialized,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        await manager.broadcast_chat(conversation_id, ws_payload)

        # Push a notification event to each non-sender's notification stream
        notif_payload = {
            "event": "chat_message",
            "title": "Nuevo mensaje",
            "body": body[:80],
            "data": {"conversation_id": conversation_id},
            "timestamp": ws_payload["timestamp"],
        }
        await manager.send_notification_multi(non_sender_ids, notif_payload)

        return serialized

    async def get_messages(
        self,
        *,
        conversation_id: str,
        requester_user_id: str,
        requester_role: str | None = None,
        limit: int = 100,
        since: str | None = None,
        before_cursor: str | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        """S-A3: ahora soporta cursor pagination.

        Cuando el caller pasa ``before_cursor``, la respuesta cambia a
        ``{"messages": [...], "next_cursor": str | None}`` para permitir
        scroll infinito en el cliente sin OFFSETs costosos.

        Para llamadas legacy (``since=`` o sin params), seguimos
        devolviendo la lista plana — sin breaking change.
        """
        from utils.pagination import decode_cursor, encode_cursor  # noqa: PLC0415

        conversation_uuid = self._parse_uuid(conversation_id)
        requester_uuid = self._parse_uuid(requester_user_id)

        conversation = await self.communication_repository.get_conversation_by_id(
            conversation_id=conversation_uuid
        )
        if not conversation:
            raise ConversationNotFoundError("Conversación no encontrada")

        is_participant = await self.communication_repository.is_participant(
            conversation_id=conversation.id,
            user_id=requester_uuid,
        )
        if not is_participant and requester_role != "admin":
            raise ConversationAccessError("No tienes acceso a esta conversación")

        since_dt: datetime | None = None
        if since:
            try:
                since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
            except ValueError:
                pass

        before = decode_cursor(before_cursor) if before_cursor else None

        messages = await self.communication_repository.list_messages(
            conversation_id=conversation.id,
            limit=limit,
            since=since_dt,
            before=before,
        )

        if before_cursor is None:
            # Modo legacy: la respuesta es una lista plana.
            return [self._serialize_message(message) for message in messages]

        next_cursor: str | None = None
        if len(messages) == limit and messages:
            tail = messages[-1]
            next_cursor = encode_cursor(tail.created_at, tail.id)

        return {
            "messages": [self._serialize_message(message) for message in messages],
            "next_cursor": next_cursor,
        }

    async def mark_conversation_read(
        self,
        *,
        conversation_id: str,
        user_id: str,
        requester_role: str | None = None,
    ) -> dict[str, Any]:
        conversation_uuid = self._parse_uuid(conversation_id)
        user_uuid = self._parse_uuid(user_id)

        try:
            conversation = await self.communication_repository.get_conversation_by_id(
                conversation_id=conversation_uuid
            )
            if not conversation:
                raise ConversationNotFoundError("Conversación no encontrada")

            is_participant = await self.communication_repository.is_participant(
                conversation_id=conversation.id,
                user_id=user_uuid,
            )
            if not is_participant and requester_role != "admin":
                raise ConversationAccessError("No tienes acceso a esta conversación")

            read_at = datetime.now(timezone.utc)
            await self.communication_repository.update_last_read(
                conversation_id=conversation.id,
                user_id=user_uuid,
                read_at=read_at,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return {"conversation_id": conversation_id, "read_at": read_at.isoformat()}

    async def list_conversations_for_user(
        self,
        *,
        user_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        user_uuid = self._parse_uuid(user_id)
        conversations = await self.communication_repository.list_conversations_for_user(
            user_id=user_uuid,
            limit=limit,
        )
        response: list[dict[str, Any]] = []
        for conversation in conversations:
            participants = await self.communication_repository.list_participants(
                conversation_id=conversation.id
            )
            unread_count = await self.communication_repository.count_unread_messages(
                conversation_id=conversation.id,
                user_id=user_uuid,
            )
            response.append(
                self._serialize_conversation(
                    conversation=conversation,
                    participants=participants,
                    unread_count=unread_count,
                )
            )
        return response

    async def get_service_conversation(
        self,
        *,
        service_id: str,
        requester_user_id: str,
        requester_role: str | None = None,
    ) -> dict[str, Any]:
        service_uuid = self._parse_uuid(service_id)
        requester_uuid = self._parse_uuid(requester_user_id)

        conversation = await self.communication_repository.get_conversation_by_context(
            service_id=service_uuid
        )
        if not conversation:
            raise ConversationNotFoundError("Conversación no encontrada")

        has_access = await self.communication_repository.is_participant(
            conversation_id=conversation.id,
            user_id=requester_uuid,
        )
        if not has_access and requester_role != "admin":
            raise ConversationAccessError("No tienes acceso a esta conversación")

        participants = await self.communication_repository.list_participants(
            conversation_id=conversation.id
        )
        return self._serialize_conversation(
            conversation=conversation,
            participants=participants,
        )

    async def _resolve_context_authorized_users(
        self,
        *,
        service_uuid: uuid.UUID | None,
        order_uuid: uuid.UUID | None,
    ) -> set[uuid.UUID]:
        authorized_groups: list[set[uuid.UUID]] = []

        if service_uuid is not None:
            result = await self.session.execute(
                select(Service).where(Service.id == service_uuid)
            )
            service = result.scalar_one_or_none()
            if service is None:
                raise ConversationNotFoundError("Servicio no encontrado")
            authorized_service_users: set[uuid.UUID] = {service.client_id}
            if service.assigned_driver_id is not None:
                authorized_service_users.add(service.assigned_driver_id)
            authorized_groups.append(authorized_service_users)

        if order_uuid is not None:
            result = await self.session.execute(
                select(Order).where(Order.id == order_uuid)
            )
            order = result.scalar_one_or_none()
            if order is None:
                raise ConversationNotFoundError("Pedido no encontrado")
            authorized_order_users: set[uuid.UUID] = {order.client_id}
            store_result = await self.session.execute(
                select(Store).where(Store.id == order.store_id)
            )
            store = store_result.scalar_one_or_none()
            if store is not None:
                authorized_order_users.add(store.owner_id)
            assignments_result = await self.session.execute(
                select(DeliveryAssignment.driver_id).where(
                    DeliveryAssignment.order_id == order_uuid,
                    DeliveryAssignment.status.in_(ACTIVE_DELIVERY_ASSIGNMENT_STATUSES),
                )
            )
            for driver_id in assignments_result.scalars():
                authorized_order_users.add(driver_id)
            authorized_groups.append(authorized_order_users)

        if not authorized_groups:
            return set()

        authorized_users = set(authorized_groups[0])
        for users in authorized_groups[1:]:
            authorized_users &= users
        return authorized_users

    async def _verify_context_authorization(
        self,
        *,
        user_uuid: uuid.UUID,
        service_uuid: uuid.UUID | None,
        order_uuid: uuid.UUID | None,
    ) -> None:
        """Raise ConversationAccessError if user_uuid is not a legitimate actor of the context."""
        authorized_users = await self._resolve_context_authorized_users(
            service_uuid=service_uuid,
            order_uuid=order_uuid,
        )
        if user_uuid not in authorized_users:
            raise ConversationAccessError(
                "Not authorized to join this conversation context"
            )

    @staticmethod
    def _serialize_conversation(
        *,
        conversation: Conversation,
        participants: list[ConversationParticipant],
        unread_count: int = 0,
    ) -> dict[str, Any]:
        context_type = "service" if conversation.service_id else "order"
        return {
            "conversation_id": str(conversation.id),
            "service_id": str(conversation.service_id) if conversation.service_id else None,
            "order_id": str(conversation.order_id) if conversation.order_id else None,
            "type": context_type,
            "title": conversation.title,
            "participants": [str(participant.user_id) for participant in participants],
            "is_active": conversation.is_active,
            "unread_count": unread_count,
            "created_at": conversation.created_at.isoformat()
            if conversation.created_at
            else None,
            "updated_at": conversation.updated_at.isoformat()
            if conversation.updated_at
            else None,
        }

    @staticmethod
    def _serialize_message(message: Message) -> dict[str, Any]:
        return {
            "message_id": str(message.id),
            "conversation_id": str(message.conversation_id),
            "sender_id": str(message.sender_user_id),
            "content": message.body,
            "message_type": message.message_type,
            "created_at": message.created_at.isoformat() if message.created_at else None,
        }

    @staticmethod
    def _parse_optional_uuid(raw_value: str | None) -> uuid.UUID | None:
        if raw_value is None or str(raw_value).strip() == "":
            return None
        return CommunicationService._parse_uuid(raw_value)

    @staticmethod
    def _sanitize_message_content(content: str) -> str:
        try:
            return normalize_text(
                content,
                field_name="Mensaje",
                max_length=MESSAGE_MAX_LENGTH,
                collapse_whitespace=False,
                empty_message="El contenido del mensaje es requerido",
                invalid_chars_message="El mensaje contiene caracteres no permitidos",
                too_long_message=f"El mensaje excede el máximo de {MESSAGE_MAX_LENGTH} caracteres",
            )
        except ValueError as exc:
            raise InvalidMessageError(str(exc)) from exc

    @staticmethod
    def _parse_uuid(raw_value: str) -> uuid.UUID:
        try:
            return uuid.UUID(str(raw_value))
        except (ValueError, TypeError) as exc:
            raise CommunicationServiceError("Identificador inválido") from exc
