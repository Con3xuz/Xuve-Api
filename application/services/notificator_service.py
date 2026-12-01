"""
NotificatorService — central dispatch for all in-app events.

Call hierarchy:
  Any service  →  NotificatorService.notify()
                     ├── INSERT notifications row (persist=True)
                     ├── manager.send_notification()  (WebSocket)
                     └── PushNotificationService      (FCM, fire-and-forget)

SECURITY: Never pass raw ORM User objects or fields that include
mfa_secret / password_hash into this service.  All payloads are
derived from explicit safe fields only.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.repositories.communication_repository import CommunicationRepository
from realtime.connection_manager import manager

if TYPE_CHECKING:
    from application.services.push_notification_service import PushNotificationService


class NotificatorService:
    def __init__(
        self,
        session: AsyncSession,
        push_service: "PushNotificationService | None" = None,
    ) -> None:
        self._session = session
        self._push = push_service
        self._repo = CommunicationRepository(session)

    async def notify(
        self,
        *,
        user_id: str,
        notification_type: str,
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> None:
        """
        Notify a single user through all available channels.

        - persist=True  → writes a row to the notifications table
        - WebSocket     → always attempted (no-op if user is offline)
        - FCM push      → attempted if push_service is set (fire-and-forget)
        """
        import uuid as _uuid

        user_uuid = _uuid.UUID(user_id)

        if persist:
            await self._repo.create_notification(
                user_id=user_uuid,
                notification_type=notification_type,
                title=title,
                body=body[:255],
            )

        payload: dict[str, Any] = {
            "event": notification_type,
            "title": title,
            "body": body,
            "data": data or {},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        # WebSocket — non-blocking
        await manager.send_notification(user_id, payload)

        # FCM — truly fire-and-forget, never blocks the caller
        if self._push is not None:
            asyncio.create_task(
                self._push.send_to_user(
                    user_id=user_id,
                    title=title,
                    body=body,
                    data=data,
                )
            )

    async def notify_multi(
        self,
        *,
        user_ids: list[str],
        notification_type: str,
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Batch notification to multiple users concurrently."""
        await asyncio.gather(
            *(
                self.notify(
                    user_id=uid,
                    notification_type=notification_type,
                    title=title,
                    body=body,
                    data=data,
                )
                for uid in user_ids
            ),
            return_exceptions=True,
        )
