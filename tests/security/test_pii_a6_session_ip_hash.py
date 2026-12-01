"""PII-A6 regression: session creation must hash the client IP before
persisting it, and the helper must produce stable, irreversible output.
"""
from __future__ import annotations

import inspect

from infrastructure.repositories.user_repository import UserRepository
from utils.pii_hash import hash_ip


def test_hash_ip_is_stable_and_irreversible():
    h1 = hash_ip("190.10.20.30")
    h2 = hash_ip("190.10.20.30")
    h3 = hash_ip("190.10.20.31")
    assert h1 == h2, "Same IP must hash to the same value (stability)"
    assert h1 != h3, "Different IPs must hash differently"
    assert "190.10.20.30" not in (h1 or ""), "Hash must not contain plaintext"
    assert hash_ip(None) is None
    assert hash_ip("   ") is None


def test_hash_ip_length_is_truncated():
    h = hash_ip("8.8.8.8")
    assert h is not None
    assert len(h) == 16, "Hash must be the documented 16-hex-char prefix"


def test_create_session_calls_hash_ip():
    src = inspect.getsource(UserRepository.create_session)
    assert "hash_ip(ip_address)" in src, (
        "create_session must hash the IP before persisting (PII-A6)"
    )
    # Make sure the raw value is not also being written.
    assert "ip_address=ip_address," not in src, (
        "Plaintext IP write path must be removed"
    )
