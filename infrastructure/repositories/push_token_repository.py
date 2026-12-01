from __future__ import annotations

import uuid

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.push_token import UserPushToken


class PushTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_active_tokens_for_user(self, *, user_id: uuid.UUID) -> list[UserPushToken]:
        result = await self._session.execute(
            select(UserPushToken).where(
                UserPushToken.user_id == user_id,
                UserPushToken.is_active.is_(True),
            )
        )
        return list(result.scalars().all())

    async def upsert_token(
        self, *, user_id: uuid.UUID, token: str, platform: str
    ) -> UserPushToken:
        """
        Insert the token if new; if the token already exists for another user,
        reassign it to the current user (device hand-off scenario).
        """
        stmt = (
            pg_insert(UserPushToken)
            .values(
                id=uuid.uuid4(),
                user_id=user_id,
                token=token,
                platform=platform,
                is_active=True,
            )
            .on_conflict_do_update(
                constraint="uq_user_push_tokens_token",
                set_={"user_id": user_id, "is_active": True},
            )
            .returning(UserPushToken)
        )
        result = await self._session.execute(stmt)
        row = result.scalar_one()
        return row

    async def deactivate_token(self, *, token: str) -> None:
        """Desactiva un token sin verificación de propietario.

        Reservado para flujos internos del backend (p. ej. tokens FCM
        marcados como UNREGISTERED por Firebase, mantenimiento). NUNCA debe
        ser invocado directamente desde una ruta pública sin antes validar
        que el ``user_id`` autenticado es dueño del token: para ese caso usar
        :meth:`deactivate_token_for_user`.
        """
        await self._session.execute(
            update(UserPushToken)
            .where(UserPushToken.token == token)
            .values(is_active=False)
        )

    async def deactivate_token_for_user(
        self, *, token: str, user_id: uuid.UUID
    ) -> bool:
        """Desactiva un token SOLO si pertenece al usuario indicado.

        Devuelve ``True`` si la fila fue desactivada y ``False`` cuando el
        token no existe o pertenece a otro usuario. Esto cierra la BOLA en la
        que un atacante autenticado podía desregistrar tokens FCM de cualquier
        otro usuario conociendo (o adivinando) el token.
        """
        result = await self._session.execute(
            update(UserPushToken)
            .where(
                UserPushToken.token == token,
                UserPushToken.user_id == user_id,
            )
            .values(is_active=False)
        )
        return (result.rowcount or 0) > 0
