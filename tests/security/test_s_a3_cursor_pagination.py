"""S-A3 regression: cursor-based pagination en hot lists.

OFFSET pagination es O(N): cuando una conversación tiene 50k mensajes y un
cliente pide la página 500, Postgres escanea 50_000 filas para descartar
49_900. La capa ``utils.pagination`` reemplaza eso con keyset pagination
sobre el par (created_at, id), que se mantiene O(log N).
"""
from __future__ import annotations

import inspect
import uuid
from datetime import datetime, timezone


def test_cursor_round_trip_preserves_payload():
    from utils.pagination import decode_cursor, encode_cursor

    ts = datetime(2026, 4, 28, 12, 30, 45, 123456, tzinfo=timezone.utc)
    item_id = uuid.uuid4()
    cursor = encode_cursor(ts, item_id)
    decoded = decode_cursor(cursor)
    assert decoded is not None
    decoded_ts, decoded_id = decoded
    assert decoded_ts == ts
    assert decoded_id == item_id


def test_cursor_invalid_input_returns_none_safely():
    from utils.pagination import decode_cursor

    # Sin levantar; estos inputs deben producir None
    assert decode_cursor(None) is None
    assert decode_cursor("") is None
    assert decode_cursor("not-base64!!!") is None
    assert decode_cursor("aGVsbG8=") is None  # base64 válido pero no es nuestro formato


def test_repository_supports_before_cursor_keyset():
    """``list_messages`` debe aceptar ``before=(datetime, uuid)`` y traducirlo
    a una cláusula keyset (created_at < cursor_at OR (== AND id < cursor_id)).
    """
    from infrastructure.repositories import communication_repository

    src = inspect.getsource(communication_repository.CommunicationRepository.list_messages)
    assert "before" in src, (
        "list_messages debe aceptar parámetro before=(datetime, uuid)"
    )
    # Debe usar OR (created_at <, AND created_at == AND id <) — keyset clásico
    assert "Message.created_at <" in src
    assert "Message.id <" in src
    # Y ordenar DESC para devolver la página anterior
    assert "Message.created_at.desc()" in src


def test_service_get_messages_returns_next_cursor_when_paging():
    """Cuando el caller pasa ``before_cursor``, la respuesta cambia a un
    dict con ``messages`` y ``next_cursor`` para scroll infinito."""
    from application.services import communication_service

    src = inspect.getsource(communication_service.CommunicationService.get_messages)
    assert "before_cursor" in src
    assert "next_cursor" in src
    assert "encode_cursor" in src or "encode_cursor(" in src


def test_chat_route_exposes_before_query_param():
    """El endpoint REST debe aceptar ``?before=`` y devolver ``next_cursor``
    en el payload cuando aplique."""
    from routes import chat_routes

    src = inspect.getsource(chat_routes)
    # Buscamos el parámetro Query "before"
    assert "before:" in src and "Query(" in src, (
        "chat_routes debe declarar ``before`` como Query(...)"
    )
    assert "before_cursor=before" in src, (
        "chat_routes debe pasar el cursor recibido al service como "
        "``before_cursor=before``"
    )
