"""
PushNotificationService — wraps Firebase Admin SDK (FCM).

Firebase Admin SDK is synchronous. All network calls are wrapped in
asyncio.to_thread() to avoid blocking the event loop.

If FIREBASE_SERVICE_ACCOUNT_JSON is not set the service degrades
gracefully: notifications are logged but not sent.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.repositories.push_token_repository import PushTokenRepository

logger = logging.getLogger(__name__)

# Firebase is optional — if not installed / configured, push is skipped
try:
    import firebase_admin  # noqa: F401
    from firebase_admin import messaging

    _FCM_AVAILABLE = firebase_admin._apps  # non-empty if initialized
except ImportError:
    messaging = None  # type: ignore[assignment]
    _FCM_AVAILABLE = False


def _fcm_ready() -> bool:
    if messaging is None:
        return False
    try:
        import firebase_admin
        return bool(firebase_admin._apps)
    except Exception:
        return False


class PushNotificationService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = PushTokenRepository(session)

    async def register_token(
        self, *, user_id: str, token: str, platform: str
    ) -> None:
        user_uuid = uuid.UUID(user_id)
        await self._repo.upsert_token(user_id=user_uuid, token=token, platform=platform)
        await self._session.commit()

    async def deregister_token(self, *, token: str, user_id: str) -> bool:
        """Desactiva un token FCM/Expo solo si pertenece al usuario autenticado.

        S4-A2: antes la desactivación se hacía únicamente por ``token``,
        permitiendo a cualquier usuario autenticado desregistrar el token de
        otra persona si lo conocía o adivinaba. Ahora se exige coincidencia
        ``token`` + ``user_id`` en la base de datos. Si no hay match se
        levanta ``PermissionError`` (mapeado a 403 en la ruta) y NO se hace
        commit, evitando filtrar la existencia del token.
        """
        user_uuid = uuid.UUID(user_id)
        affected = await self._repo.deactivate_token_for_user(
            token=token, user_id=user_uuid
        )
        if not affected:
            # Rollback explícito: no hubo cambios pero queremos asegurar que
            # cualquier estado pendiente de la sesión quede limpio.
            await self._session.rollback()
            raise PermissionError(
                "El token no pertenece al usuario autenticado o no existe"
            )
        await self._session.commit()
        return True

    async def send_to_user(
        self,
        *,
        user_id: str,
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        if not _fcm_ready():
            logger.debug("FCM not configured — push notification skipped for user %s", user_id)
            return

        user_uuid = uuid.UUID(user_id)
        tokens = await self._repo.get_active_tokens_for_user(user_id=user_uuid)
        if not tokens:
            return

        data_str = {k: str(v) for k, v in (data or {}).items()}

        async def _send_one(token_row: Any) -> None:
            message = messaging.Message(
                notification=messaging.Notification(title=title, body=body),
                data=data_str,
                token=token_row.token,
            )
            try:
                await asyncio.to_thread(messaging.send, message)
            except Exception as exc:
                err_str = str(exc)
                if "UNREGISTERED" in err_str or "INVALID_ARGUMENT" in err_str:
                    await self._repo.deactivate_token(token=token_row.token)
                    logger.info("Deactivated stale FCM token for user %s", user_id)
                else:
                    logger.warning("FCM send failed for user %s: %s", user_id, exc)

        await asyncio.gather(*(_send_one(t) for t in tokens), return_exceptions=True)
