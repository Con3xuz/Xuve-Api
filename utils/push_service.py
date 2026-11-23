"""
Servicio de Notificaciones Push para Xuve SuperApp.
===================================================
Soporte para Expo Push Notifications (iOS y Android) y FCM.
Envía alertas a los dispositivos móviles de usuarios y socios cuando
la app está en segundo plano o cerrada.
"""

import os
import logging
from typing import Any, Dict, List, Optional, Union
import httpx

logger = logging.getLogger(__name__)

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
EXPO_ACCESS_TOKEN = os.environ.get("EXPO_ACCESS_TOKEN", "")


def is_expo_push_token(token: str) -> bool:
    """Valida si un token tiene el formato estándar de Expo."""
    if not isinstance(token, str):
        return False
    t = token.strip()
    return (t.startswith("ExponentPushToken[") or t.startswith("ExpoPushToken[")) and t.endswith("]")


async def send_push_notification(
    to: Union[str, List[str]],
    title: str,
    body: str,
    data: Optional[Dict[str, Any]] = None,
    sound: str = "default",
    badge: Optional[int] = None,
    channel_id: Optional[str] = "default",
) -> Dict[str, Any]:
    """
    Envía una o más notificaciones push a través de Expo Push API.
    Best-effort: no lanza excepciones al caller; registra advertencias en caso de fallo.
    """
    if isinstance(to, str):
        tokens = [to]
    elif isinstance(to, list):
        tokens = [t for t in to if isinstance(t, str) and t.strip()]
    else:
        return {"success": False, "error": "Tokens inválidos"}

    # Filtrar tokens válidos de Expo
    expo_tokens = [t.strip() for t in tokens if is_expo_push_token(t)]
    if not expo_tokens:
        logger.debug("No hay tokens válidos de Expo para enviar notificación: %s", tokens)
        return {"success": False, "sent_count": 0, "reason": "No valid expo tokens"}

    # Construir payloads (Expo soporta hasta 100 mensajes por lote)
    messages = []
    for token in expo_tokens:
        msg: Dict[str, Any] = {
            "to": token,
            "title": title,
            "body": body,
            "sound": sound,
            "priority": "high",
        }
        if data:
            msg["data"] = data
        if badge is not None:
            msg["badge"] = badge
        if channel_id:
            msg["channelId"] = channel_id
        messages.append(msg)

    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
        "Content-Type": "application/json",
    }
    if EXPO_ACCESS_TOKEN:
        headers["Authorization"] = f"Bearer {EXPO_ACCESS_TOKEN}"

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(EXPO_PUSH_URL, json=messages, headers=headers)
            if resp.status_code == 200:
                result = resp.json()
                logger.info("Push notification enviada a %d destinatarios", len(messages))
                return {"success": True, "sent_count": len(messages), "result": result}
            else:
                logger.warning(
                    "Error al enviar push notification: HTTP %d - %s",
                    resp.status_code,
                    resp.text,
                )
                return {"success": False, "status_code": resp.status_code, "error": resp.text}
    except Exception as exc:
        logger.warning("Fallo al enviar push notification a Expo: %s", exc)
        return {"success": False, "error": str(exc)}

