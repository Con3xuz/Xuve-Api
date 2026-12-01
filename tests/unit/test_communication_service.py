from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from application.services.communication_service import (
    CommunicationService,
    ConversationAccessError,
)

pytestmark = pytest.mark.asyncio


def _build_conversation(
    *,
    conversation_id: uuid.UUID,
    service_id: uuid.UUID | None,
    order_id: uuid.UUID | None,
    title: str | None = None,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=conversation_id,
        service_id=service_id,
        order_id=order_id,
        title=title,
        is_active=True,
        created_at=now,
        updated_at=now,
    )


def _build_participant(*, user_id: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(user_id=user_id)


async def test_start_conversation_derives_participants_from_context_ignoring_client_payload(
    async_session_mock: AsyncMock,
) -> None:
    starter_id = uuid.uuid4()
    service_id = uuid.uuid4()
    authorized_peer_id = uuid.uuid4()
    injected_user_id = uuid.uuid4()
    conversation_id = uuid.uuid4()

    communication_repository = AsyncMock()
    communication_repository.get_conversation_by_context.return_value = _build_conversation(
        conversation_id=conversation_id,
        service_id=service_id,
        order_id=None,
        title="Servicio activo",
    )
    communication_repository.list_participants.return_value = [
        _build_participant(user_id=starter_id),
        _build_participant(user_id=authorized_peer_id),
    ]

    service = CommunicationService(
        session=async_session_mock,
        communication_repository=communication_repository,
    )
    service._resolve_context_authorized_users = AsyncMock(
        return_value={starter_id, authorized_peer_id}
    )

    payload = await service.start_conversation(
        starter_user_id=str(starter_id),
        participant_user_ids=[str(injected_user_id), "no-es-uuid"],
        service_id=str(service_id),
        title="chat",
    )

    service._resolve_context_authorized_users.assert_awaited_once_with(
        service_uuid=service_id,
        order_uuid=None,
    )
    added_user_ids = {
        call.kwargs["user_id"]
        for call in communication_repository.add_participant.await_args_list
    }
    assert injected_user_id not in added_user_ids
    assert added_user_ids == {starter_id, authorized_peer_id}
    assert payload["existing"] is True
    async_session_mock.commit.assert_awaited_once()


async def test_start_conversation_rejects_when_starter_not_in_authorized_context(
    async_session_mock: AsyncMock,
) -> None:
    starter_id = uuid.uuid4()
    service_id = uuid.uuid4()
    another_user_id = uuid.uuid4()

    communication_repository = AsyncMock()
    service = CommunicationService(
        session=async_session_mock,
        communication_repository=communication_repository,
    )
    service._resolve_context_authorized_users = AsyncMock(return_value={another_user_id})

    with pytest.raises(ConversationAccessError):
        await service.start_conversation(
            starter_user_id=str(starter_id),
            participant_user_ids=[str(another_user_id)],
            service_id=str(service_id),
        )

    communication_repository.get_conversation_by_context.assert_not_called()
    communication_repository.add_participant.assert_not_called()
    async_session_mock.commit.assert_not_called()
    async_session_mock.rollback.assert_not_called()
