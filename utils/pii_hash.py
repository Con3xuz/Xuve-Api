"""Hashing irreversible para PII de bajo riesgo (PII-A6).

Caso de uso: queremos correlacionar la IP del usuario para detectar abuso
sin retener la IP plana. Usamos HMAC-SHA256 con la clave de aplicación
``OMNI_ENCRYPTION_KEY``. La salida son 16 caracteres hex — espacio
suficiente (2^64) para distinguir clientes del mismo usuario sin permitir
geolocalizar el original.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from functools import lru_cache

_HASH_LEN = 16  # 64 bits — colisiones despreciables para auditoría operativa


@lru_cache(maxsize=1)
def _key() -> bytes:
    # Strict key separation: PII hashing reuses ``OMNI_ENCRYPTION_KEY`` by
    # design (both protect at-rest user data) but MUST NOT fall back to
    # ``JWT_SECRET`` — that mixes the auth-signing trust domain with the
    # PII trust domain. Fail closed if the encryption key is missing.
    raw = os.environ.get("OMNI_ENCRYPTION_KEY", "")
    if not raw:
        raise RuntimeError(
            "OMNI_ENCRYPTION_KEY environment variable must be set for PII "
            "hashing. No fallback is permitted."
        )
    return raw.encode()


def hash_ip(ip: str | None) -> str | None:
    """Retorna un hash truncado y estable para la IP entregada, o ``None``."""
    if ip is None:
        return None
    normalized = ip.strip()
    if not normalized:
        return None
    digest = hmac.new(_key(), normalized.encode(), hashlib.sha256).hexdigest()
    return digest[:_HASH_LEN]
