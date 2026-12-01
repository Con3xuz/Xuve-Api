"""WebSocket authentication — payload-based handshake.

The JWT is no longer accepted from ``websocket.query_params`` because
query strings are systematically captured by access logs, reverse
proxies and observability stacks, leaking long-lived bearer tokens.
Instead, after ``accept()`` the client must send a JSON frame of the
form::

    {"type": "authenticate", "token": "<access_token>"}

within ``AUTH_TIMEOUT_SECONDS`` (5 s). Otherwise the socket is closed
with code 1008 (Policy Violation).
"""

from __future__ import annotations

import asyncio
import json

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from infrastructure.database import AsyncSessionLocal
from infrastructure.repositories.user_repository import UserRepository
from application.services.auth_service import AuthService

AUTH_TIMEOUT_SECONDS = 5.0
AUTH_MESSAGE_TYPE = "authenticate"

# RFC 6455 status codes
_WS_POLICY_VIOLATION = 1008
_WS_APP_UNAUTHORIZED = 4001  # application-level Unauthorized


class WebSocketAuthError(Exception):
    pass


async def _safe_close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code=code)
    except Exception:
        # Already closed by the peer or transport — nothing to do.
        pass


async def ws_authenticate(websocket: WebSocket) -> dict:
    """Accept the socket and authenticate via the first JSON message.

    Flow:
      1. ``accept()`` the upgrade so we can read frames.
      2. Wait up to ``AUTH_TIMEOUT_SECONDS`` for a JSON message of type
         ``authenticate`` carrying a ``token`` field.
      3. Validate the token through ``AuthService.authenticate_token``.

    Raises:
        WebSocketAuthError — on any failure. The socket is closed
        beforehand with code 1008 (timeout / malformed handshake) or
        4001 (invalid token).
    """
    await websocket.accept()

    try:
        raw = await asyncio.wait_for(
            websocket.receive_text(), timeout=AUTH_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError as exc:
        await _safe_close(websocket, code=_WS_POLICY_VIOLATION)
        raise WebSocketAuthError("Authentication timeout") from exc
    except WebSocketDisconnect as exc:
        raise WebSocketAuthError("Client disconnected before auth") from exc

    try:
        message = json.loads(raw)
    except (TypeError, ValueError) as exc:
        await _safe_close(websocket, code=_WS_POLICY_VIOLATION)
        raise WebSocketAuthError("Malformed authentication payload") from exc

    if (
        not isinstance(message, dict)
        or message.get("type") != AUTH_MESSAGE_TYPE
        or not isinstance(message.get("token"), str)
        or not message.get("token")
    ):
        await _safe_close(websocket, code=_WS_POLICY_VIOLATION)
        raise WebSocketAuthError("Invalid authentication payload")

    token: str = message["token"]

    async with AsyncSessionLocal() as session:
        user_repo = UserRepository(session=session)
        service = AuthService(session=session, user_repository=user_repo)
        try:
            user = await service.authenticate_token(token)
        except Exception as exc:
            await _safe_close(websocket, code=_WS_APP_UNAUTHORIZED)
            raise WebSocketAuthError("Invalid or expired token") from exc

    return user
