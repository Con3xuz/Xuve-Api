"""HMAC-signed time-limited URLs for sensitive uploads (PII-A1).

Layered defense in depth. Existing routes still enforce JWT + ownership;
this module adds a second gate so that an URL leaked outside the trusted
client cannot be replayed indefinitely.

Layout of a signed URL::

    /api/uploads/<filename>?u=<user_id>&e=<expires_epoch>&s=<sig>

The signature binds the filename, the requesting user and the expiration:
ifany of those three is tampered with, ``verify_upload_signature`` rejects
the request.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time

DEFAULT_TTL_SECONDS = 600  # 10 minutes
_SIG_LEN = 32  # truncated SHA-256 hex


def _secret() -> bytes:
    # Strict key separation: this module MUST NOT fall back to JWT_SECRET
    # or OMNI_ENCRYPTION_KEY. Reusing those keys for HMAC URL signing
    # cross-contaminates trust domains — a leaked upload signing key
    # would otherwise compromise JWT verification or DB field decryption.
    raw = os.environ.get("UPLOAD_URL_SIGNING_SECRET", "")
    if not raw:
        raise RuntimeError(
            "UPLOAD_URL_SIGNING_SECRET environment variable must be set "
            "for upload URL signing. No fallback is permitted."
        )
    return raw.encode()


def _payload(filename: str, user_id: str, expires: int) -> bytes:
    return f"{filename}|{user_id}|{expires}".encode()


def sign_upload_url(
    *,
    filename: str,
    user_id: str,
    ttl: int = DEFAULT_TTL_SECONDS,
    base_path: str = "/api/uploads",
) -> str:
    """Return a signed URL like ``/api/uploads/<filename>?u=&e=&s=``."""
    expires = int(time.time()) + int(ttl)
    sig = hmac.new(_secret(), _payload(filename, user_id, expires), hashlib.sha256).hexdigest()[:_SIG_LEN]
    # urlencode is overkill — values are constrained to ascii safe forms
    return f"{base_path.rstrip('/')}/{filename}?u={user_id}&e={expires}&s={sig}"


def verify_upload_signature(
    *,
    filename: str,
    user_id: str,
    expires: str | int | None,
    signature: str | None,
) -> bool:
    if not signature or expires is None:
        return False
    try:
        expires_int = int(expires)
    except (TypeError, ValueError):
        return False
    if expires_int <= int(time.time()):
        return False
    expected = hmac.new(
        _secret(), _payload(filename, user_id, expires_int), hashlib.sha256
    ).hexdigest()[:_SIG_LEN]
    return hmac.compare_digest(expected, signature)
