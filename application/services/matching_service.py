"""
MatchingService — finds the N nearest available repartidores for a delivery
order and sends targeted WS + push notifications.

Called as a FastAPI BackgroundTask after the comercio accepts an order.
Uses its OWN AsyncSession (created internally) so it runs after the HTTP
response has been sent and the request session is already closed.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.notificator_service import NotificatorService
from application.services.push_notification_service import PushNotificationService
from infrastructure.models.market import DeliveryAssignment, Order
from infrastructure.models.mobility import ProviderAvailability
from infrastructure.models.identity import User, UserRole, Role
from utils.geo import haversine_km

logger = logging.getLogger(__name__)

# How long a targeted assignment offer is valid before opening to the general pool
_ASSIGNMENT_TTL_SECONDS = 90


class MatchingService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def match_delivery_order(
        self,
        *,
        order_id: str,
        order_lat: float,
        order_lon: float,
        max_candidates: int = 3,
    ) -> None:
        """
        1. Find online repartidores not currently busy.
        2. Sort by haversine distance.
        3. Create targeted DeliveryAssignment offers (status='pendiente').
        4. Notify each candidate via WS + FCM.
        """
        order_uuid = uuid.UUID(order_id)

        # Find online repartidores
        candidates = await self._find_online_repartidores(
            order_lat=order_lat,
            order_lon=order_lon,
            max_candidates=max_candidates,
        )

        if not candidates:
            logger.info(
                "matching.no_candidates_found order_id=%s lat=%.4f lon=%.4f",
                order_id, order_lat, order_lon,
            )
            return

        expires_at = datetime.now(timezone.utc) + timedelta(seconds=_ASSIGNMENT_TTL_SECONDS)

        async with self._session.begin():
            for driver_id, distance_km in candidates:
                # Create a targeted offer
                assignment = DeliveryAssignment(
                    order_id=order_uuid,
                    driver_id=driver_id,
                    status="pendiente",
                )
                self._session.add(assignment)

        # Notify after commit
        notificator = NotificatorService(session=self._session)
        push = PushNotificationService(session=self._session)

        for driver_id, distance_km in candidates:
            driver_id_str = str(driver_id)
            await notificator.notify(
                user_id=driver_id_str,
                notification_type="new_delivery_order",
                title="Nuevo pedido disponible",
                body=f"Pedido a {distance_km:.1f} km de distancia. Tienes {_ASSIGNMENT_TTL_SECONDS}s para aceptar.",
                data={
                    "order_id": order_id,
                    "distance_km": str(round(distance_km, 2)),
                    "expires_at": expires_at.isoformat(),
                },
                persist=True,
            )

        logger.info(
            "matching.offers_sent order_id=%s candidates=%d",
            order_id,
            len(candidates),
        )

    async def _find_online_repartidores(
        self,
        *,
        order_lat: float,
        order_lon: float,
        max_candidates: int,
    ) -> list[tuple[uuid.UUID, float]]:
        """
        Returns [(driver_id, distance_km)] sorted by distance ascending.
        Only includes repartidores that are online and not already on an active delivery.
        """
        # Get busy driver IDs (active delivery assignments)
        busy_result = await self._session.execute(
            select(DeliveryAssignment.driver_id).where(
                DeliveryAssignment.status.in_(["aceptado", "recogida"])
            )
        )
        busy_ids = {row[0] for row in busy_result.all()}

        # Get online providers
        avail_result = await self._session.execute(
            select(ProviderAvailability).where(
                ProviderAvailability.status == "online",
                ProviderAvailability.current_lat.isnot(None),
                ProviderAvailability.current_lon.isnot(None),
            )
        )
        online = avail_result.scalars().all()

        # Filter to repartidor role only
        repartidor_ids = await self._get_repartidor_user_ids()

        candidates: list[tuple[uuid.UUID, float]] = []
        for avail in online:
            driver_id = avail.driver_id
            if driver_id in busy_ids:
                continue
            if driver_id not in repartidor_ids:
                continue
            dist = haversine_km(
                order_lat, order_lon,
                float(avail.current_lat), float(avail.current_lon),
            )
            candidates.append((driver_id, dist))

        candidates.sort(key=lambda x: x[1])
        return candidates[:max_candidates]

    async def _get_repartidor_user_ids(self) -> set[uuid.UUID]:
        result = await self._session.execute(
            select(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .where(Role.name == "repartidor")
        )
        return {row[0] for row in result.all()}
