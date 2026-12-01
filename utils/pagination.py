"""S-A3: cursor-based pagination para listados con alta cardinalidad.

OFFSET pagination en Postgres es O(N) — el motor escanea N filas para
descartarlas. A 10k mensajes por conversación, paginar por offset es
inviable. La alternativa es **keyset pagination** con cursor opaco:

    cursor = base64(f"{iso_ts}|{uuid}")

El cliente recibe ``next_cursor`` en la respuesta y lo incluye en la
siguiente request. Las queries usan ``WHERE (created_at, id) < cursor``
sobre un índice compuesto, permanecen O(log N) sin importar el offset.
"""
from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime


def encode_cursor(created_at: datetime, item_id: uuid.UUID | str) -> str:
    """Encode (created_at, id) as an opaque URL-safe cursor."""
    payload = f"{created_at.isoformat()}|{item_id}"
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    """Decode a cursor or return None when input is empty/invalid.

    Devuelve ``None`` cuando el cursor es inválido en lugar de levantar —
    el caller decide si rechazar el request o tratarlo como sin cursor.
    """
    if not cursor:
        return None
    try:
        # Restaurar el padding que strip() eliminó al codificar
        padding = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode((cursor + padding).encode("ascii")).decode("utf-8")
        ts_str, id_str = raw.split("|", 1)
        return datetime.fromisoformat(ts_str), uuid.UUID(id_str)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
