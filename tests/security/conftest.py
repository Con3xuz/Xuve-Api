"""Shared environment for the security regression suite.

These tests do NOT need a real database — they exercise the security contracts
of pure-Python code paths (HMAC verification, encryption helpers, atomic SQL
statements rendered against an in-memory engine, configuration files).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# Reproducible Fernet key for the cedula encryption test.
os.environ.setdefault(
    "OMNI_ENCRYPTION_KEY",
    "regression-test-encryption-key-do-not-use-in-prod",
)
os.environ.setdefault("JWT_SECRET", "regression-test-jwt-secret")
# Sprint 2: signed upload URLs no longer fall back to JWT/encryption
# keys, so the regression suite must provide a dedicated signing secret.
os.environ.setdefault(
    "UPLOAD_URL_SIGNING_SECRET",
    "regression-test-upload-url-signing-secret",
)
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/omni_security_test",
)
