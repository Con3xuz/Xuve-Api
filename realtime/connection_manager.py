"""
WebSocket ConnectionManager — proceso único (MVP).

# SINGLE-PROCESS ONLY
# En despliegue multi-worker (múltiples procesos uvicorn) este manager
# no comparte estado entre procesos. Migrar a Redis pub/sub cuando se
# escale horizontalmente.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict

from fastapi import WebSocket
from starlette.websockets import WebSocketState


class ConnectionManager:
    def __init__(self) -> None:
        # conversation_id → set of active WebSocket connections
        self._chat: dict[str, set[WebSocket]] = defaultdict(set)
        # user_id → set of active WebSocket connections
        self._notifications: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    # ── Chat rooms ────────────────────────────────────────────────────────

    async def connect_chat(self, conversation_id: str, websocket: WebSocket) -> None:
        # The socket is already accepted by ws_authenticate before this call.
        async with self._lock:
            self._chat[conversation_id].add(websocket)

    async def disconnect_chat(self, conversation_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            self._chat[conversation_id].discard(websocket)
            if not self._chat[conversation_id]:
                del self._chat[conversation_id]

    async def broadcast_chat(self, conversation_id: str, payload: dict) -> None:
        """Broadcasts to all sockets in the room. Dead sockets are removed."""
        async with self._lock:
            sockets = set(self._chat.get(conversation_id, set()))

        dead: list[WebSocket] = []
        coros = []
        for ws in sockets:
            if ws.client_state == WebSocketState.CONNECTED:
                coros.append(ws.send_json(payload))
            else:
                dead.append(ws)

        results = await asyncio.gather(*coros, return_exceptions=True)

        # Collect sockets that errored during send
        for ws, result in zip(sockets - set(dead), results):
            if isinstance(result, Exception):
                dead.append(ws)

        if dead:
            async with self._lock:
                for ws in dead:
                    self._chat[conversation_id].discard(ws)

    # ── Notification streams ──────────────────────────────────────────────

    async def connect_notification(self, user_id: str, websocket: WebSocket) -> None:
        # The socket is already accepted by ws_authenticate before this call.
        async with self._lock:
            self._notifications[user_id].add(websocket)

    async def disconnect_notification(self, user_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            self._notifications[user_id].discard(websocket)
            if not self._notifications[user_id]:
                del self._notifications[user_id]

    async def send_notification(self, user_id: str, payload: dict) -> None:
        """Push a notification event to all sessions of a user."""
        async with self._lock:
            sockets = set(self._notifications.get(user_id, set()))

        dead: list[WebSocket] = []
        coros = []
        for ws in sockets:
            if ws.client_state == WebSocketState.CONNECTED:
                coros.append(ws.send_json(payload))
            else:
                dead.append(ws)

        results = await asyncio.gather(*coros, return_exceptions=True)

        for ws, result in zip(sockets - set(dead), results):
            if isinstance(result, Exception):
                dead.append(ws)

        if dead:
            async with self._lock:
                for ws in dead:
                    self._notifications[user_id].discard(ws)

    async def send_notification_multi(self, user_ids: list[str], payload: dict) -> None:
        """Batch notification to multiple users concurrently."""
        await asyncio.gather(
            *(self.send_notification(uid, payload) for uid in user_ids),
            return_exceptions=True,
        )

    def is_user_online(self, user_id: str) -> bool:
        """Returns True if the user has at least one active notification socket."""
        return bool(self._notifications.get(user_id))


# Module-level singleton — import this everywhere
manager = ConnectionManager()
