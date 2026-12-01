from __future__ import annotations

import re
from typing import Any

# ─────────────────── helpers básicos (formato XXXX-X####) ───────────────────


def mask_phone(value: str | None) -> str:
    """Mask a phone number, keeping only the last 4 digits: +58 412-555-1234 → XXXX-X1234"""
    digits = re.sub(r"\D", "", value or "")
    if len(digits) >= 4:
        return f"XXXX-X{digits[-4:]}"
    return "XXXX-XXXX"


def mask_document_id(value: str | None) -> str:
    """Mask a document ID, keeping only the last 4 alphanumeric chars: V-12345678 → XXXX-X5678"""
    alphanum = re.sub(r"[^A-Za-z0-9]", "", (value or "").strip())
    if len(alphanum) >= 4:
        return f"XXXX-X{alphanum[-4:]}"
    return "XXXX-XXXX"


def mask_account(value: str | None) -> str:
    """Mask an account/IBAN number, keeping only the last 4 digits."""
    digits = re.sub(r"\D", "", value or "")
    if len(digits) >= 4:
        return f"XXXX-X{digits[-4:]}"
    return "XXXX-XXXX"


# ───────────── redacción de logs de auditoría (formato +58****1234) ─────────────


def redact_phone_for_log(value: Any) -> str:
    """Mask phone preserving country/operator prefix: +584125551234 → +58****1234.

    Si la cadena empieza con ``+`` se conservan los 3 primeros caracteres del
    prefijo y los últimos 4 dígitos. En caso contrario se preservan solo los
    últimos 4 dígitos.
    """
    if value is None:
        return "****"
    raw = str(value).strip()
    if not raw:
        return "****"
    digits = re.sub(r"\D", "", raw)
    if len(digits) < 4:
        return "****"
    last4 = digits[-4:]
    if raw.startswith("+") and len(raw) >= 4:
        prefix = raw[:3]  # ej "+58"
        return f"{prefix}****{last4}"
    return f"****{last4}"


def redact_document_id_for_log(value: Any) -> str:
    """Mask cédula/RIF preserving the letter prefix: V-12345678 → V-****5678."""
    if value is None:
        return "****"
    raw = str(value).strip()
    if not raw:
        return "****"
    digits = re.sub(r"\D", "", raw)
    if len(digits) < 4:
        return "****"
    last4 = digits[-4:]
    head = raw[0]
    if head.isalpha():
        return f"{head.upper()}-****{last4}"
    return f"****{last4}"


def redact_reference_for_log(value: Any) -> str:
    """Mask a bank/payment reference, leaving only the last 4 chars visible."""
    if value is None:
        return "****"
    raw = str(value).strip()
    if not raw:
        return "****"
    if len(raw) <= 4:
        return f"****{raw}"
    return f"****{raw[-4:]}"


# Claves cuyos valores se enmascaran cuando aparecen en ``details`` de audit
# logs, ya sea en el nivel raíz o anidadas. La búsqueda es case-insensitive.
_PHONE_KEYS = frozenset({
    "phone", "telefono", "teléfono", "phone_number", "movil", "móvil", "celular",
})
_DOCUMENT_KEYS = frozenset({
    "cedula", "cédula", "document_id", "documento", "ci", "rif", "dni",
})
_REFERENCE_KEYS = frozenset({
    "reference", "referencia", "bank_reference", "payment_reference",
    "external_reference", "provider_reference", "account_number", "iban",
    "cuenta", "numero_cuenta", "número_cuenta",
})


def _classify_key(key: str) -> str | None:
    k = key.lower().strip()
    if k in _PHONE_KEYS:
        return "phone"
    if k in _DOCUMENT_KEYS:
        return "document"
    if k in _REFERENCE_KEYS:
        return "reference"
    return None


def redact_audit_details(value: Any) -> Any:
    """Recursively redact phones, document IDs and bank references in audit log payloads.

    Reglas:
      - Recorre dict/list/tuple sin mutar el original (clones defensivos).
      - Cuando una clave coincide con un PII conocido (``phone``, ``cedula``,
        ``reference``, etc.), reemplaza el valor con su versión enmascarada
        dejando los últimos 4 caracteres en claro.
      - No toca claves desconocidas (no inferimos PII por contenido para
        evitar redactar montos o IDs internos).
      - Tipos no contenedores y no-string se devuelven sin cambios.
    """
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for k, v in value.items():
            kind = _classify_key(str(k)) if isinstance(k, str) else None
            if kind == "phone":
                redacted[k] = redact_phone_for_log(v)
            elif kind == "document":
                redacted[k] = redact_document_id_for_log(v)
            elif kind == "reference":
                redacted[k] = redact_reference_for_log(v)
            else:
                redacted[k] = redact_audit_details(v)
        return redacted
    if isinstance(value, list):
        return [redact_audit_details(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_audit_details(item) for item in value)
    return value
