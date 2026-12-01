from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import unquote, urlparse


CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
PHONE_PATTERN = re.compile(r"^[0-9+\-\s()]{7,20}$")
KYC_INTERNAL_UPLOAD_PATH_PATTERN = re.compile(
    r"^/api/uploads/[a-f0-9]{32}_[0-9]{10,}\.(?:jpg|jpeg|png|webp|pdf)$"
)


def normalize_text(
    value: Any,
    *,
    field_name: str = "Texto",
    min_length: int = 1,
    max_length: int | None = None,
    reject_angle_brackets: bool = True,
    collapse_whitespace: bool = True,
    empty_message: str | None = None,
    invalid_chars_message: str | None = None,
    too_long_message: str | None = None,
) -> str:
    """Normalize a user-controlled text field and reject XSS-prone characters."""
    raw = "" if value is None else str(value)
    cleaned = raw.strip()
    if collapse_whitespace:
        cleaned = " ".join(cleaned.split())

    if len(cleaned) < min_length:
        raise ValueError(empty_message or f"{field_name} inválido")
    if max_length is not None and len(cleaned) > max_length:
        raise ValueError(
            too_long_message or f"{field_name} excede el máximo de {max_length} caracteres"
        )
    if CONTROL_CHARS_PATTERN.search(cleaned):
        raise ValueError(invalid_chars_message or f"{field_name} contiene caracteres no permitidos")
    if reject_angle_brackets and ("<" in cleaned or ">" in cleaned):
        raise ValueError(invalid_chars_message or f"{field_name} contiene caracteres no permitidos")
    return cleaned


def normalize_optional_text(
    value: Any,
    *,
    field_name: str = "Texto",
    min_length: int = 1,
    max_length: int | None = None,
    reject_angle_brackets: bool = True,
    collapse_whitespace: bool = True,
    none_if_blank: bool = True,
    empty_message: str | None = None,
    invalid_chars_message: str | None = None,
    too_long_message: str | None = None,
) -> str | None:
    if value is None:
        return None
    if str(value).strip() == "" and none_if_blank:
        return None
    return normalize_text(
        value,
        field_name=field_name,
        min_length=min_length,
        max_length=max_length,
        reject_angle_brackets=reject_angle_brackets,
        collapse_whitespace=collapse_whitespace,
        empty_message=empty_message,
        invalid_chars_message=invalid_chars_message,
        too_long_message=too_long_message,
    )


def validate_phone_number(value: Any) -> str:
    normalized = normalize_text(
        value,
        field_name="Teléfono",
        min_length=7,
        max_length=20,
        reject_angle_brackets=True,
        invalid_chars_message="Teléfono contiene caracteres no permitidos",
    )
    if not PHONE_PATTERN.fullmatch(normalized):
        raise ValueError("Formato de teléfono inválido")
    return normalized


def validate_renderable_url(
    value: Any,
    *,
    field_name: str = "URL",
    allowed_schemes: Iterable[str] = ("https", "http"),
    allow_relative_path: bool = True,
    none_if_blank: bool = False,
) -> str | None:
    if value is None:
        return None

    stripped = str(value).strip()
    if not stripped:
        if none_if_blank:
            return None
        raise ValueError(f"{field_name} inválida")
    if CONTROL_CHARS_PATTERN.search(stripped) or "<" in stripped or ">" in stripped:
        raise ValueError(f"{field_name} contiene caracteres no permitidos")
    if any(ch.isspace() for ch in stripped):
        raise ValueError(f"{field_name} contiene caracteres no permitidos")

    if allow_relative_path and stripped.startswith("/"):
        if stripped.startswith("//") or "\\" in stripped:
            raise ValueError(f"{field_name} inválida")
        return stripped

    parsed = urlparse(stripped)
    allowed = {scheme.lower() for scheme in allowed_schemes}
    if parsed.scheme.lower() not in allowed or not parsed.netloc:
        raise ValueError(f"{field_name} debe comenzar con http://, https:// o /")
    return stripped


def validate_kyc_document_url(
    value: Any,
    *,
    field_name: str = "URL del documento",
    allow_pending: bool = True,
    none_if_blank: bool = False,
) -> str | None:
    """
    Strict KYC document reference validator (Sprint 3).

    KYC documents must reference INTERNAL files only — they are stored under
    /api/uploads/ behind the signed-URL gateway. We explicitly reject any
    http/https/ftp/file/data/javascript scheme to block:
      * SSRF / data exfiltration via reviewer-side fetches
      * Reviewer browsers being navigated to attacker-controlled domains
      * Bypass of the antivirus + signed-URL pipeline (Sprint 4 PII layer)

    The only accepted shapes are:
      - the literal "pending" sentinel (when ``allow_pending`` is True), used
        by the wizard before the user uploads a file.
      - a validated internal path that matches
        /api/uploads/<32 hex>_<unix-ts>.{jpg,jpeg,png,webp,pdf}
    """
    if value is None:
        return None

    stripped = str(value).strip()
    if not stripped:
        if none_if_blank:
            return None
        raise ValueError(f"{field_name} inválida")
    if allow_pending and stripped == "pending":
        return stripped

    if CONTROL_CHARS_PATTERN.search(stripped) or "<" in stripped or ">" in stripped:
        raise ValueError(f"{field_name} contiene caracteres no permitidos")
    if any(ch.isspace() for ch in stripped):
        raise ValueError(f"{field_name} contiene caracteres no permitidos")

    # Reject any URL containing a scheme — KYC must reference internal uploads only.
    parsed = urlparse(stripped)
    if parsed.scheme:
        raise ValueError(
            f"{field_name} no puede ser una URL externa; use solo referencias internas a /api/uploads/"
        )
    if not stripped.startswith("/") or stripped.startswith("//") or "\\" in stripped:
        raise ValueError(f"{field_name} debe apuntar a /api/uploads/")
    if not stripped.startswith("/api/uploads/"):
        raise ValueError(f"{field_name} debe apuntar a /api/uploads/")

    decoded_path = unquote(stripped)
    if any(segment in {"", ".", ".."} for segment in decoded_path.split("/")[1:]):
        raise ValueError(f"{field_name} contiene una ruta inválida")
    if not KYC_INTERNAL_UPLOAD_PATH_PATTERN.fullmatch(decoded_path):
        raise ValueError(f"{field_name} contiene un nombre de archivo inválido")
    return stripped
