"""
WebSocket endpoints.

/ws/chat/{conversation_id}  — real-time chat room (replaces 5s polling)
/ws/notifications           — per-user server-push notification stream
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from application.services.communication_service import (
    CommunicationService,
    ConversationAccessError,
    ConversationNotFoundError,
)
from infrastructure.database import AsyncSessionLocal
from infrastructure.repositories.communication_repository import CommunicationRepository
from realtime.auth import WebSocketAuthError, ws_authenticate
from realtime.connection_manager import manager

router = APIRouter(tags=["WebSockets"])


@router.websocket("/ws/chat/{conversation_id}")
async def ws_chat(conversation_id: str, websocket: WebSocket) -> None:
    """
    Real-time chat.  Connect to ws://host/ws/chat/<id> and, within 5 s,
    send the handshake frame ``{"type":"authenticate","token":"<JWT>"}``.
    Tokens MUST NOT be passed in the URL — query strings leak into logs.

    On connect   → validates JWT + conversation membership
    On receive   → persists message, broadcasts to all participants
    On disconnect → removes socket from ConnectionManager
    """
    # 1. Auth
    try:
        user = await ws_authenticate(websocket)
    except WebSocketAuthError:
        return  # socket already closed inside ws_authenticate

    user_id: str = user["user_id"]

    # 2. Check conversation membership before accepting
    async with AsyncSessionLocal() as session:
        svc = CommunicationService(
            session=session,
            communication_repository=CommunicationRepository(session),
        )
        try:
            # Reuse existing access check: get_messages validates membership
            await svc.get_messages(
                conversation_id=conversation_id,
                requester_user_id=user_id,
                limit=1,
            )
        except (ConversationNotFoundError, ConversationAccessError):
            await websocket.close(code=4003)  # Forbidden
            return

    await manager.connect_chat(conversation_id, websocket)

    try:
        while True:
            data = await websocket.receive_json()
            content: str = data.get("content", "").strip()
            if not content:
                continue

            async with AsyncSessionLocal() as session:
                svc = CommunicationService(
                    session=session,
                    communication_repository=CommunicationRepository(session),
                )
                try:
                    msg = await svc.send_message(
                        conversation_id=conversation_id,
                        sender_user_id=user_id,
                        content=content,
                        message_type=data.get("message_type", "text"),
                    )
                except (ConversationNotFoundError, ConversationAccessError):
                    await websocket.send_json({"event": "error", "detail": "Acceso denegado"})
                    continue
                except Exception:
                    await websocket.send_json({"event": "error", "detail": "Error al enviar mensaje"})
                    continue

            # Broadcast to all room members (including sender for confirmation)
            await manager.broadcast_chat(
                conversation_id,
                {
                    "event": "new_message",
                    **msg,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )

    except WebSocketDisconnect:
        await manager.disconnect_chat(conversation_id, websocket)
    except Exception:
        await manager.disconnect_chat(conversation_id, websocket)


@router.websocket("/ws/notifications")
async def ws_notifications(websocket: WebSocket) -> None:
    """
    Per-user notification stream.  Connect to ws://host/ws/notifications
    and, within 5 s, send the handshake frame
    ``{"type":"authenticate","token":"<JWT>"}``. Tokens MUST NOT be passed
    in the URL — query strings leak into logs.

    Server-push only.  Client may send ping frames to keep the connection alive.
    """
    try:
        user = await ws_authenticate(websocket)
    except WebSocketAuthError:
        return

    user_id: str = user["user_id"]
    await manager.connect_notification(user_id, websocket)

    # Send a welcome event so the client knows it's live
    await websocket.send_json({
        "event": "connected",
        "user_id": user_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })

    try:
        while True:
            # Keep connection alive; ignore any client messages (heartbeat/ping)
            await asyncio.wait_for(websocket.receive_text(), timeout=60.0)
    except asyncio.TimeoutError:
        # No message in 60s — send a server-side ping to detect dead connections
        try:
            await websocket.send_json({"event": "ping"})
        except Exception:
            await manager.disconnect_notification(user_id, websocket)
            return
    except WebSocketDisconnect:
        await manager.disconnect_notification(user_id, websocket)
    except Exception:
        await manager.disconnect_notification(user_id, websocket)
