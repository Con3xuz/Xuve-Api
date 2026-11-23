"""
Rutas de WebSockets para Xuve SuperApp.
=======================================
Punto de entrada para conexiones en tiempo real de chat, viajes y telemetría.
"""

import json
import logging
from typing import Optional
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, status
from datetime import datetime, timezone

from utils.websocket_manager import ws_manager, authenticate_ws_token
from models.chat_models import ChatConversationModel, ChatMessageModel
from models.service_models import ServiceModel
from controllers.chat_controller import create_message_internal
from controllers.notification_controller import send_notification

logger = logging.getLogger(__name__)

router = APIRouter(tags=["WebSockets"])


@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    token: Optional[str] = Query(None),
):
    """
    Canal WebSocket unificado con autenticación por token JWT o sesión.
    Conectar con ws://host/api/ws?token=<TOKEN>
    """
    user = await authenticate_ws_token(token)
    if not user:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    user_id = user["user_id"]
    role = user.get("role", "user")
    await ws_manager.connect(websocket, user_id)

    # Si es conductor o repartidor activo, suscribir a canal de solicitudes pendientes
    if role in ("socio_conductor", "socio_repartidor", "driver"):
        ws_manager.join_room(websocket, "drivers:available")

    # Mensaje de bienvenida / handshake
    await websocket.send_text(
        json.dumps(
            {
                "type": "connection_established",
                "user_id": user_id,
                "role": role,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
    )

    try:
        while True:
            data_text = await websocket.receive_text()
            try:
                data = json.loads(data_text)
            except json.JSONDecodeError:
                await websocket.send_text(json.dumps({"type": "error", "message": "JSON inválido"}))
                continue

            action = data.get("action") or data.get("type")

            # 1. PING / PONG (Keep-Alive)
            if action == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "timestamp": datetime.now(timezone.utc).isoformat()}))

            # 2. SUSCRIPCIÓN A SALA (chat o servicio)
            elif action == "subscribe":
                room = data.get("room")
                if not room:
                    await websocket.send_text(json.dumps({"type": "error", "message": "Campo 'room' requerido"}))
                    continue

                # Validación de acceso para salas de chat y de servicio
                if room.startswith("chat:"):
                    conv_id = room.replace("chat:", "")
                    conv = await ChatConversationModel.find_one(
                        {"conversation_id": conv_id, "participants": user_id}
                    )
                    if not conv:
                        await websocket.send_text(json.dumps({"type": "error", "message": "Acceso denegado a esta conversación"}))
                        continue

                elif room.startswith("service:"):
                    svc_id = room.replace("service:", "")
                    svc = await ServiceModel.find_one({"service_id": svc_id})
                    if not svc or (svc.get("user_id") != user_id and svc.get("driver_id") != user_id and role != "admin"):
                        await websocket.send_text(json.dumps({"type": "error", "message": "Acceso denegado a este servicio"}))
                        continue

                ws_manager.join_room(websocket, room)
                await websocket.send_text(json.dumps({"type": "subscribed", "room": room}))

            # 3. DESUSCRIPCIÓN DE SALA
            elif action == "unsubscribe":
                room = data.get("room")
                if room:
                    ws_manager.leave_room(websocket, room)
                    await websocket.send_text(json.dumps({"type": "unsubscribed", "room": room}))

            # 4. MENSAJE DE CHAT EN TIEMPO REAL
            elif action in ("chat_message", "send_message"):
                conv_id = data.get("conversation_id")
                content = (data.get("content") or data.get("text") or "").strip()
                if not conv_id or not content:
                    await websocket.send_text(json.dumps({"type": "error", "message": "conversation_id y content requeridos"}))
                    continue

                conv = await ChatConversationModel.find_one(
                    {"conversation_id": conv_id, "participants": user_id}
                )
                if not conv:
                    await websocket.send_text(json.dumps({"type": "error", "message": "Conversación no encontrada o no autorizada"}))
                    continue

                # Guardar mensaje en base de datos
                msg_doc = await create_message_internal(
                    conversation_id=conv_id,
                    sender_id=user_id,
                    sender_name=user.get("name", "Usuario"),
                    content=content,
                )

                # Actualizar timestamp de la conversación
                await ChatConversationModel.update_one(
                    {"conversation_id": conv_id},
                    {"$set": {"updated_at": datetime.now(timezone.utc).isoformat()}},
                )

                event_payload = {
                    "type": "new_chat_message",
                    "conversation_id": conv_id,
                    "message": msg_doc,
                }

                # Difundir a la sala de chat
                await ws_manager.broadcast_to_room(f"chat:{conv_id}", event_payload)

                # Notificar a los participantes por push si no están en la sala
                for pid in conv.get("participants", []):
                    if pid != user_id and pid != "support_xuve":
                        await send_notification(
                            user_id=pid,
                            notif_type="new_message",
                            title=f"Mensaje de {user.get('name', 'Usuario')}",
                            message=content[:100],
                            data={"conversation_id": conv_id},
                        )

            # 5. TELEMETRÍA Y UBICACIÓN GPS DEL CONDUCTOR (En Viaje o Disponible)
            elif action in ("driver_location", "location_update"):
                lat = data.get("lat")
                lng = data.get("lng")
                heading = data.get("heading", 0.0)
                speed = data.get("speed", 0.0)
                service_id = data.get("service_id")

                if lat is None or lng is None:
                    continue

                location_event = {
                    "type": "driver_location",
                    "driver_id": user_id,
                    "lat": lat,
                    "lng": lng,
                    "heading": heading,
                    "speed": speed,
                    "service_id": service_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }

                # Si está asignado a un viaje activo, retransmitir al pasajero en la sala del viaje
                if service_id:
                    await ws_manager.broadcast_to_room(f"service:{service_id}", location_event, exclude=websocket)
                    # Persistir última ubicación en el documento del viaje
                    await ServiceModel.update_one(
                        {"service_id": service_id},
                        {
                            "$set": {
                                "driver_current_lat": lat,
                                "driver_current_lng": lng,
                                "driver_heading": heading,
                                "driver_speed": speed,
                                "driver_location_updated_at": location_event["timestamp"],
                            }
                        },
                    )

            else:
                await websocket.send_text(json.dumps({"type": "unknown_action", "action": action}))

    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception as exc:
        logger.warning("Error en conexión WebSocket para %s: %s", user_id, exc)
        ws_manager.disconnect(websocket)

