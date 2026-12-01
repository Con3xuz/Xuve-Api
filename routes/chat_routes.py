"""
Chat Routes - Sistema de mensajería operativa para OMNI SuperApp
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.communication_service import (
    CommunicationService,
    CommunicationServiceError,
    ConversationAccessError,
    ConversationNotFoundError,
    InvalidConversationContextError,
    InvalidMessageError,
)
# SSE/WebSocket: cuando se active la transición desde polling, reemplazar
# el intervalo de ChatScreen.tsx por una conexión a /chat/conversations/{id}/events
# (Server-Sent Events) o un WebSocket. El parámetro ?since= de /messages ya
# provee el mismo contrato de datos, facilitando la migración sin cambios de schema.
from infrastructure.database import get_async_session
from infrastructure.repositories.communication_repository import CommunicationRepository
from utils.auth import get_current_user
from utils.rate_limiter import get_user_and_ip_rate_limit_key, limiter

router = APIRouter(prefix="/chat", tags=["Chat"])


def get_communication_service(
    session: AsyncSession = Depends(get_async_session),
) -> CommunicationService:
    return CommunicationService(
        session=session,
        communication_repository=CommunicationRepository(session),
    )


def _map_communication_exception(exc: Exception) -> None:
    if isinstance(exc, ConversationNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ConversationAccessError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, (InvalidConversationContextError, InvalidMessageError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, CommunicationServiceError):
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Error interno de comunicación") from exc



@router.get("/conversations")
async def get_conversations(
    user: dict = Depends(get_current_user),
    communication_service: CommunicationService = Depends(get_communication_service),
):
    """Obtener todas las conversaciones del usuario"""
    try:
        conversations = await communication_service.list_conversations_for_user(
            user_id=user["user_id"],
            limit=50,
        )
    except Exception as exc:
        _map_communication_exception(exc)
    return {"conversations": conversations}


@limiter.limit("10/minute", key_func=get_user_and_ip_rate_limit_key)
@router.post("/conversations")
async def create_conversation(
    request: Request,
    user: dict = Depends(get_current_user),
    communication_service: CommunicationService = Depends(get_communication_service),
):
    """Crear nueva conversación vinculada a service_id u order_id"""
    body = await request.json()
    service_id = body.get("service_id")
    order_id = body.get("order_id")
    if not service_id and not order_id:
        raise HTTPException(
            status_code=400,
            detail="service_id u order_id es requerido para abrir una conversación",
        )

    title = body.get("title") or body.get("type")
    initial_message = body.get("initial_message")

    try:
        result = await communication_service.start_conversation(
            starter_user_id=user["user_id"],
            service_id=service_id,
            order_id=order_id,
            title=title,
        )
        response: dict = {
            "conversation": result["conversation"],
            "existing": result["existing"],
        }
        if isinstance(initial_message, str) and initial_message.strip():
            message = await communication_service.send_message(
                conversation_id=result["conversation"]["conversation_id"],
                sender_user_id=user["user_id"],
                content=initial_message,
            )
            response["message"] = message
        return response
    except Exception as exc:
        _map_communication_exception(exc)


@router.get("/conversations/{conversation_id}/messages")
async def get_messages(
    conversation_id: str,
    since: str | None = Query(
        default=None,
        description="ISO-8601 timestamp — retorna solo mensajes posteriores a este momento. "
        "Usado por el cliente para polling incremental (evita re-descargar mensajes ya recibidos).",
    ),
    before: str | None = Query(
        default=None,
        description="S-A3: cursor opaco devuelto en ``next_cursor``. Permite "
        "scroll infinito hacia atrás (mensajes más antiguos) sin OFFSETs costosos.",
    ),
    limit: int = Query(default=100, ge=1, le=200),
    user: dict = Depends(get_current_user),
    communication_service: CommunicationService = Depends(get_communication_service),
):
    """Obtener mensajes de una conversación. Soporta ?since= y ?before= (cursor)."""
    try:
        result = await communication_service.get_messages(
            conversation_id=conversation_id,
            requester_user_id=user["user_id"],
            requester_role=user.get("role"),
            limit=limit,
            since=since,
            before_cursor=before,
        )
    except Exception as exc:
        _map_communication_exception(exc)
    if isinstance(result, dict):
        # Modo cursor: devolvemos messages + next_cursor para scroll infinito.
        return result
    return {"messages": result}


@router.post("/conversations/{conversation_id}/read")
async def mark_conversation_read(
    conversation_id: str,
    user: dict = Depends(get_current_user),
    communication_service: CommunicationService = Depends(get_communication_service),
):
    """Marcar todos los mensajes de la conversación como leídos para el usuario actual."""
    try:
        result = await communication_service.mark_conversation_read(
            conversation_id=conversation_id,
            user_id=user["user_id"],
            requester_role=user.get("role"),
        )
    except Exception as exc:
        _map_communication_exception(exc)
    return result


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    communication_service: CommunicationService = Depends(get_communication_service),
):
    """Enviar mensaje a una conversación"""
    body = await request.json()
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        raise HTTPException(status_code=400, detail="Contenido requerido")

    try:
        message = await communication_service.send_message(
            conversation_id=conversation_id,
            sender_user_id=user["user_id"],
            content=content,
            message_type=body.get("message_type", "text"),
        )
    except Exception as exc:
        _map_communication_exception(exc)
    return {"message": message}


@router.get("/service/{service_type}/{service_id}")
async def get_service_conversation(
    service_type: str,
    service_id: str,
    user: dict = Depends(get_current_user),
    communication_service: CommunicationService = Depends(get_communication_service),
):
    """
    Obtener conversación de un servicio activo (viaje, entrega, alquiler)
    """
    _ = service_type
    try:
        conversation = await communication_service.get_service_conversation(
            service_id=service_id,
            requester_user_id=user["user_id"],
            requester_role=user.get("role"),
        )
        messages = await communication_service.get_messages(
            conversation_id=conversation["conversation_id"],
            requester_user_id=user["user_id"],
            requester_role=user.get("role"),
            limit=100,
        )
    except Exception as exc:
        _map_communication_exception(exc)

    return {
        "conversation_id": conversation["conversation_id"],
        "messages": messages,
    }


@limiter.limit("10/minute", key_func=get_user_and_ip_rate_limit_key)
@router.post("/service")
async def create_service_conversation(
    request: Request,
    user: dict = Depends(get_current_user),
    communication_service: CommunicationService = Depends(get_communication_service),
):
    """
    Crear conversación para un servicio u orden activa
    """
    body = await request.json()
    service_id = body.get("service_id")
    order_id = body.get("order_id")
    if not service_id and not order_id:
        raise HTTPException(status_code=400, detail="Faltan datos requeridos")

    title = body.get("title") or body.get("service_type")

    try:
        result = await communication_service.start_conversation(
            starter_user_id=user["user_id"],
            service_id=service_id,
            order_id=order_id,
            title=title,
        )
    except Exception as exc:
        _map_communication_exception(exc)

    return {
        "conversation_id": result["conversation"]["conversation_id"],
        "conversation": result["conversation"],
        "existing": result["existing"],
    }
