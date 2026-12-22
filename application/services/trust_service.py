from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.identity import Session as UserSession, User
from infrastructure.models.market import Store
from infrastructure.repositories.market_repository import MarketRepository
from infrastructure.repositories.trust_repository import TrustRepository
from utils.observability import get_logger, log_event

logger = get_logger(__name__)

ORDER_RATEABLE_STATUSES = {"completada", "en_disputa"}
STRIKE_AUTO_BAN_THRESHOLD = 3


class TrustServiceError(Exception):
    pass


class RatingAlreadyExistsError(TrustServiceError):
    pass


class OrderNotRateableError(TrustServiceError):
    pass


class DisputeAlreadyExistsError(TrustServiceError):
    pass


class DisputeNotFoundError(TrustServiceError):
    pass


class OrderNotFoundError(TrustServiceError):
    pass


class UserNotFoundError(TrustServiceError):
    pass


class TrustService:
    def __init__(
        self,
        session: AsyncSession,
        trust_repository: TrustRepository,
        market_repository: MarketRepository,
    ):
        self.session = session
        self.trust_repository = trust_repository
        self.market_repository = market_repository

    # ──────────────────────────────── RATINGS ────────────────────────────────

    async def submit_rating(
        self,
        *,
        order_id: str,
        rater_user_id: str,
        score: int,
        comment: str | None = None,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        rater_uuid = self._parse_uuid(rater_user_id)

        if not 1 <= score <= 5:
            raise TrustServiceError("El puntaje debe estar entre 1 y 5")

        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=False
            )
            if not order:
                raise TrustServiceError("Pedido no encontrado")
            if order.status not in ORDER_RATEABLE_STATUSES:
                raise OrderNotRateableError(
                    "El pedido debe estar 'completada' o 'en_disputa' para poder valorar"
                )

            rated_id = await self._resolve_rated_id(order, rater_uuid)

            existing = await self.trust_repository.get_rating_for_order_by_rater(
                order_id=order_uuid, rater_id=rater_uuid
            )
            if existing:
                raise RatingAlreadyExistsError("Ya valoraste este pedido")

            rating = await self.trust_repository.create_order_rating(
                order_id=order_uuid,
                rater_id=rater_uuid,
                rated_id=rated_id,
                score=score,
                comment=comment.strip() if comment else None,
            )

            await self._update_user_rating_avg(rated_id)
            await self._maybe_update_store_rating_avg(rated_id)

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        log_event(
            logger,
            "trust.rating.submitted",
            order_id=order_id,
            rater_id=rater_user_id,
            score=score,
        )
        return {
            "rating_id": str(rating.id),
            "order_id": order_id,
            "score": rating.score,
            "created_at": rating.created_at.isoformat(),
        }

    async def _resolve_rated_id(self, order: Any, rater_uuid: uuid.UUID) -> uuid.UUID:
        """Determina quién es el destinatario de la valoración según quién valora."""
        if rater_uuid == order.client_id:
            store = await self.market_repository.get_store_by_id(store_id=order.store_id)
            if not store:
                raise TrustServiceError("Tienda no encontrada")
            return store.owner_id

        store = await self.market_repository.get_store_by_id(store_id=order.store_id)
        if store and rater_uuid == store.owner_id:
            return order.client_id

        assignment = await self.market_repository.get_delivery_assignment(order_id=order.id)
        if assignment and assignment.driver_id == rater_uuid:
            return order.client_id

        raise TrustServiceError("No tienes permiso para valorar este pedido")

    async def _update_user_rating_avg(self, user_id: uuid.UUID) -> None:
        avg, count = await self.trust_repository.get_avg_rating_for_user(rated_id=user_id)
        await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(rating_avg=avg if count > 0 else None, total_ratings=count)
        )

    async def _maybe_update_store_rating_avg(self, rated_id: uuid.UUID) -> None:
        """Si el usuario valorado es dueño de una tienda, actualiza el promedio de la tienda."""
        result = await self.session.execute(
            select(Store).where(Store.owner_id == rated_id).limit(1)
        )
        store = result.scalar_one_or_none()
        if store:
            avg, count = await self.trust_repository.get_avg_rating_for_user(rated_id=rated_id)
            await self.session.execute(
                update(Store)
                .where(Store.owner_id == rated_id)
                .values(rating_avg=avg if count > 0 else None, total_ratings=count)
            )

    async def get_order_ratings_summary(
        self,
        *,
        order_id: str,
        requester_user_id: str,
        requester_role: str | None = None,
    ) -> dict[str, Any]:
        """Devuelve puntajes del pedido. Los comentarios son anónimos.

        BOLA guard (S4-A1): solo las partes involucradas (cliente, dueño de la
        tienda, conductor/repartidor asignado) o un admin pueden leer los
        ratings. Si no autorizado se levanta ``OrderNotFoundError`` (mapeado a
        HTTP 404 en la ruta) para evitar enumeración de pedidos.
        """
        order_uuid = self._parse_uuid(order_id)
        requester_uuid = self._parse_uuid(requester_user_id)

        order = await self.market_repository.get_order_by_id(
            order_id=order_uuid, for_update=False, include_items=False
        )
        if not order:
            raise OrderNotFoundError("Pedido no encontrado")

        is_admin = requester_role in {"admin", "admin_ops"}
        is_party = await self._is_order_party(order=order, user_uuid=requester_uuid)
        if not (is_admin or is_party):
            # 404 en lugar de 403: evita confirmar la existencia del pedido a
            # un atacante que esté enumerando UUIDs.
            raise OrderNotFoundError("Pedido no encontrado")

        ratings = await self.trust_repository.get_ratings_for_order(order_id=order_uuid)
        return {
            "order_id": order_id,
            "ratings": [
                {
                    "score": r.score,
                    "created_at": r.created_at.isoformat(),
                }
                for r in ratings
            ],
            "count": len(ratings),
        }

    async def _is_order_party(self, *, order: Any, user_uuid: uuid.UUID) -> bool:
        if user_uuid == order.client_id:
            return True
        store = await self.market_repository.get_store_by_id(store_id=order.store_id)
        if store and user_uuid == store.owner_id:
            return True
        assignment = await self.market_repository.get_delivery_assignment(order_id=order.id)
        if assignment and assignment.driver_id == user_uuid:
            return True
        return False

    async def get_user_rating_summary(self, *, user_id: str) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        result = await self.session.execute(
            select(User.rating_avg, User.total_ratings).where(User.id == user_uuid)
        )
        row = result.one_or_none()
        if row is None:
            raise UserNotFoundError("Usuario no encontrado")
        return {
            "user_id": user_id,
            "rating_avg": float(row[0]) if row[0] is not None else None,
            "total_ratings": int(row[1]) if row[1] else 0,
        }

    # ──────────────────────────────── DISPUTES ───────────────────────────────

    async def open_dispute(
        self,
        *,
        order_id: str,
        complainant_user_id: str,
        reason: str,
    ) -> dict[str, Any]:
        order_uuid = self._parse_uuid(order_id)
        complainant_uuid = self._parse_uuid(complainant_user_id)

        try:
            order = await self.market_repository.get_order_by_id(
                order_id=order_uuid, for_update=True, include_items=False
            )
            if not order:
                raise TrustServiceError("Pedido no encontrado")
            if order.client_id != complainant_uuid:
                raise TrustServiceError("Solo el cliente puede abrir una disputa")
            if order.status in {"cancelada", "completada", "creada"}:
                raise TrustServiceError(
                    f"No se puede disputar un pedido en estado '{order.status}'"
                )
            if order.status == "en_disputa":
                raise DisputeAlreadyExistsError("Ya existe una disputa activa para este pedido")

            existing = await self.trust_repository.get_dispute_by_order(order_id=order_uuid)
            if existing:
                raise DisputeAlreadyExistsError("Ya existe una disputa para este pedido")

            dispute = await self.trust_repository.create_dispute(
                order_id=order_uuid,
                complainant_id=complainant_uuid,
                reason=reason.strip(),
            )
            await self.market_repository.update_order_status(order=order, status="en_disputa")
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        await self._notify_admins_new_dispute(order_id=order_id, dispute_id=str(dispute.id))

        log_event(
            logger,
            "trust.dispute.opened",
            order_id=order_id,
            complainant_id=complainant_user_id,
        )
        return self._serialize_dispute(dispute)

    async def _notify_admins_new_dispute(
        self, *, order_id: str, dispute_id: str
    ) -> None:
        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415
            from infrastructure.models.identity import Role, UserRole  # noqa: PLC0415

            stmt = (
                select(User.id)
                .join(UserRole, User.id == UserRole.user_id)
                .join(Role, UserRole.role_id == Role.id)
                .where(Role.name.in_(["admin", "admin_ops"]))
                .where(User.is_active.is_(True))
            )
            result = await self.session.execute(stmt)
            admin_ids = [str(row[0]) for row in result.all()]

            if admin_ids:
                notificator = NotificatorService(session=self.session)
                await notificator.notify_multi(
                    user_ids=admin_ids,
                    notification_type="new_dispute",
                    title="Nueva Disputa",
                    body=(
                        f"Se abrió una disputa para el pedido #{order_id[:8]}. "
                        "Requiere revisión inmediata."
                    ),
                    data={
                        "order_id": order_id,
                        "dispute_id": dispute_id,
                        "type": "dispute",
                    },
                )
        except Exception:
            pass

    async def resolve_dispute(
        self,
        *,
        dispute_id: str,
        admin_user_id: str,
        resolution: str,
        new_status: str,
    ) -> dict[str, Any]:
        dispute_uuid = self._parse_uuid(dispute_id)
        if new_status not in {"resuelta", "cerrada"}:
            raise TrustServiceError("Estado inválido. Debe ser 'resuelta' o 'cerrada'")

        try:
            dispute = await self.trust_repository.get_dispute_by_id(
                dispute_id=dispute_uuid, for_update=True
            )
            if not dispute:
                raise DisputeNotFoundError("Disputa no encontrada")
            if dispute.status in {"resuelta", "cerrada"}:
                raise TrustServiceError("La disputa ya fue resuelta")

            dispute = await self.trust_repository.update_dispute(
                dispute=dispute,
                status=new_status,
                resolution=resolution.strip(),
                resolved_at=datetime.now(timezone.utc),
            )

            order = await self.market_repository.get_order_by_id(
                order_id=dispute.order_id, for_update=True, include_items=False
            )
            if order and order.status == "en_disputa":
                final_order_status = "completada" if new_status == "resuelta" else "cancelada"
                await self.market_repository.update_order_status(
                    order=order, status=final_order_status
                )

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        try:
            from application.services.notificator_service import NotificatorService  # noqa: PLC0415

            notificator = NotificatorService(session=self.session)
            await notificator.notify(
                user_id=str(dispute.complainant_id),
                notification_type="dispute_resolved",
                title="Disputa resuelta",
                body=f"Tu disputa fue {new_status}.",
                data={"dispute_id": dispute_id, "status": new_status},
            )
        except Exception:
            pass

        log_event(
            logger,
            "trust.dispute.resolved",
            dispute_id=dispute_id,
            admin_id=admin_user_id,
            new_status=new_status,
        )
        return self._serialize_dispute(dispute)

    async def list_disputes(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        disputes = await self.trust_repository.list_disputes(status=status, limit=limit)
        return [self._serialize_dispute(d) for d in disputes]

    # ──────────────────────────────── STRIKES ────────────────────────────────

    async def issue_strike(
        self,
        *,
        target_user_id: str,
        reason: str,
        issued_by_user_id: str,
    ) -> dict[str, Any]:
        target_uuid = self._parse_uuid(target_user_id)

        try:
            result = await self.session.execute(
                select(User).where(User.id == target_uuid).with_for_update()
            )
            user = result.scalar_one_or_none()
            if not user:
                raise UserNotFoundError("Usuario no encontrado")

            new_strikes = (user.strikes or 0) + 1
            user.strikes = new_strikes

            was_banned = new_strikes >= STRIKE_AUTO_BAN_THRESHOLD
            if was_banned:
                user.is_active = False
                user.is_banned = True
                user.ban_reason = reason
                # Revocar todas las sesiones activas
                await self.session.execute(
                    update(UserSession)
                    .where(UserSession.user_id == target_uuid)
                    .where(UserSession.revoked_at.is_(None))
                    .values(revoked_at=datetime.now(timezone.utc))
                )

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        if was_banned:
            try:
                from application.services.notificator_service import NotificatorService  # noqa: PLC0415

                notificator = NotificatorService(session=self.session)
                await notificator.notify(
                    user_id=target_user_id,
                    notification_type="account_banned",
                    title="Cuenta suspendida",
                    body=(
                        "Tu cuenta ha sido suspendida por acumular incumplimientos repetidos. "
                        "Contacta soporte para más información."
                    ),
                    data={"strikes": new_strikes, "reason": reason},
                )
            except Exception:
                pass

        log_event(
            logger,
            "trust.strike.issued",
            target_user_id=target_user_id,
            new_strikes=new_strikes,
            was_banned=was_banned,
            issued_by=issued_by_user_id,
        )
        return {
            "user_id": target_user_id,
            "strikes": new_strikes,
            "is_active": not was_banned,
            "was_banned": was_banned,
            "reason": reason,
        }

    # ─────────────────────────────── HELPERS ─────────────────────────────────

    @staticmethod
    def _serialize_dispute(dispute: Any) -> dict[str, Any]:
        return {
            "dispute_id": str(dispute.id),
            "order_id": str(dispute.order_id),
            "complainant_id": str(dispute.complainant_id),
            "reason": dispute.reason,
            "status": dispute.status,
            "resolution": dispute.resolution,
            "resolved_at": dispute.resolved_at.isoformat() if dispute.resolved_at else None,
            "created_at": dispute.created_at.isoformat() if dispute.created_at else None,
            "updated_at": dispute.updated_at.isoformat() if dispute.updated_at else None,
        }

    @staticmethod
    def _parse_uuid(raw_value: str | None) -> uuid.UUID:
        if raw_value is None:
            raise TrustServiceError("Identificador inválido")
        try:
            return uuid.UUID(str(raw_value))
        except (ValueError, TypeError) as exc:
            raise TrustServiceError("Identificador inválido") from exc
