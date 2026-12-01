"""Symmetric encryption utilities for sensitive database fields (e.g., MFA secrets).

Key derivation: PBKDF2-SHA256 (100 000 iterations) over OMNI_ENCRYPTION_KEY,
using a fixed application salt. The resulting 256-bit key is fed into Fernet
(AES-128-CBC + HMAC-SHA256), which provides authenticated encryption.

Usage:
    from utils.crypto import encrypt_field, decrypt_field

    stored = encrypt_field(plaintext_secret)   # → ~180-char URL-safe token
    recovered = decrypt_field(stored)           # → original plaintext
"""
from __future__ import annotations

import base64
import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

# Fixed application salt — changing this invalidates all previously encrypted values.
_KDF_SALT = b"omni-superapp-field-encryption-v1"
_KDF_ITERATIONS = 100_000


@lru_cache(maxsize=1)
def _get_fernet() -> Fernet:
    raw_key = os.environ.get("OMNI_ENCRYPTION_KEY", "")
    if not raw_key:
        raise ValueError(
            "OMNI_ENCRYPTION_KEY environment variable must be set for field encryption."
        )
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_KDF_SALT,
        iterations=_KDF_ITERATIONS,
    )
    derived_key = kdf.derive(raw_key.encode())
    return Fernet(base64.urlsafe_b64encode(derived_key))


def encrypt_field(plaintext: str) -> str:
    """Encrypt a sensitive string for database storage (AES-128-CBC + HMAC-SHA256).

    Returns a URL-safe base64 Fernet token (~180 chars for a 32-char input).
    Each call produces a different ciphertext (random IV) but decrypts to the same value.
    """
    return _get_fernet().encrypt(plaintext.encode()).decode()


def decrypt_field(ciphertext: str) -> str:
    """Decrypt a Fernet token produced by encrypt_field.

    Raises ValueError on any integrity failure (wrong key, truncation, tampering).
    """
    try:
        return _get_fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise ValueError(
            "Field decryption failed — data may be corrupted or encrypted with a different key."
        ) from exc
