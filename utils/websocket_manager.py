"""
Gestor de Conexiones WebSocket para Xuve SuperApp.
==================================================
Maneja streaming bidireccional en tiempo real:
- Mensajería instantánea de chat por conversación.
- Estados de servicios de transporte / pedidos.
- Telemetría y ubicación GPS de conductores y repartidores.
- Alertas y notificaciones reactivas por usuario.
"""

import json
import logging
from typing import Dict, Set, Optional, Any
from fastapi import WebSocket, status
from datetime import datetime, timezone
import jwt

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self):
        # user_id -> set of active WebSockets
        self.user_connections: Dict[str, Set[WebSocket]] = {}
        # room_name -> set of WebSockets subscribed
        self.room_subscriptions: Dict[str, Set[WebSocket]] = {}
        # websocket -> set of rooms subscribed (para cleanup al desconectar)
        self.socket_rooms: Dict[WebSocket, Set[str]] = {}
        # websocket -> user_id
        self.socket_user: Dict[WebSocket, str] = {}

    async def connect(self, websocket: WebSocket, user_id: str):
        """Acepta la conexión y registra al usuario."""
        await websocket.accept()

        if user_id not in self.user_connections:
            self.user_connections[user_id] = set()
        self.user_connections[user_id].add(websocket)

        self.socket_rooms[websocket] = set()
        self.socket_user[websocket] = user_id

        # Suscribir automáticamente a su canal personal
        self.join_room(websocket, f"user:{user_id}")

        logger.info("WebSocket conectado para usuario %s (total sockets: %d)", user_id, len(self.user_connections[user_id]))

    def disconnect(self, websocket: WebSocket):
        """Limpia la conexión y sus suscripciones."""
        user_id = self.socket_user.pop(websocket, None)
        if user_id and user_id in self.user_connections:
            self.user_connections[user_id].discard(websocket)
            if not self.user_connections[user_id]:
                del self.user_connections[user_id]

        rooms = self.socket_rooms.pop(websocket, set())
        for room in rooms:
            if room in self.room_subscriptions:
                self.room_subscriptions[room].discard(websocket)
                if not self.room_subscriptions[room]:
                    del self.room_subscriptions[room]

        logger.info("WebSocket desconectado para usuario %s", user_id or "desconocido")

    def join_room(self, websocket: WebSocket, room: str):
        """Suscribe un WebSocket a una sala específica."""
        if room not in self.room_subscriptions:
            self.room_subscriptions[room] = set()
        self.room_subscriptions[room].add(websocket)

        if websocket in self.socket_rooms:
            self.socket_rooms[websocket].add(room)
        else:
            self.socket_rooms[websocket] = {room}

    def leave_room(self, websocket: WebSocket, room: str):
        """Desuscribe un WebSocket de una sala."""
        if room in self.room_subscriptions:
            self.room_subscriptions[room].discard(websocket)
            if not self.room_subscriptions[room]:
                del self.room_subscriptions[room]

        if websocket in self.socket_rooms:
            self.socket_rooms[websocket].discard(room)

    async def send_personal_message(self, user_id: str, message: Dict[str, Any]):
        """Envía un mensaje a todas las conexiones activas de un usuario."""
        sockets = self.user_connections.get(user_id, set())
        if not sockets:
            return

        dead_sockets = set()
        payload = json.dumps(message)
        for ws in list(sockets):
            try:
                await ws.send_text(payload)
            except Exception:
                dead_sockets.add(ws)

        for ws in dead_sockets:
            self.disconnect(ws)

    async def broadcast_to_room(
        self, room: str, message: Dict[str, Any], exclude: Optional[WebSocket] = None
    ):
        """Difunde un mensaje a todos los clientes suscritos a una sala."""
        sockets = self.room_subscriptions.get(room, set())
        if not sockets:
            return

        dead_sockets = set()
        payload = json.dumps(message)
        for ws in list(sockets):
            if exclude and ws == exclude:
                continue
            try:
                await ws.send_text(payload)
            except Exception:
                dead_sockets.add(ws)

        for ws in dead_sockets:
            self.disconnect(ws)

    async def broadcast_all(self, message: Dict[str, Any]):
        """Difunde a todas las conexiones abiertas."""
        payload = json.dumps(message)
        dead_sockets = set()
        for sockets in self.user_connections.values():
            for ws in list(sockets):
                try:
                    await ws.send_text(payload)
                except Exception:
                    dead_sockets.add(ws)

        for ws in dead_sockets:
            self.disconnect(ws)


# Instancia singleton compartida
ws_manager = ConnectionManager()


async def authenticate_ws_token(token: Optional[str]) -> Optional[dict]:
    """
    Autentica el token proporcionado por WebSocket (Bearer JWT o token de sesión).
    Retorna el diccionario del usuario o None si es inválido.
    """
    if not token:
        return None

    clean_token = token.strip()
    if clean_token.startswith("Bearer "):
        clean_token = clean_token.split(" ", 1)[1].strip()

    from utils.auth import JWT_SECRET, JWT_ALGORITHM
    from models.user_models import UserModel, UserSessionModel

    # 1. Probar si es sesión Google / BD
    session = await UserSessionModel.find_by_token(clean_token)
    if session:
        expires_at = session.get("expires_at")
        if isinstance(expires_at, str):
            try:
                expires_dt = datetime.fromisoformat(expires_at)
                if expires_dt.tzinfo is None:
                    expires_dt = expires_dt.replace(tzinfo=timezone.utc)
                if expires_dt < datetime.now(timezone.utc):
                    return None
            except Exception:
                return None
        user = await UserModel.find_by_id(session.get("user_id"))
        if user and user.get("status", "active") == "active":
            return user
        return None

    # 2. Probar como JWT
    try:
        payload = jwt.decode(clean_token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user = await UserModel.find_by_id(payload.get("user_id"))
        if not user or user.get("status", "active") != "active":
            return None
        if int(payload.get("tv", 0)) != int(user.get("token_version", 0)):
            return None
        return user
    except Exception:
        return None

