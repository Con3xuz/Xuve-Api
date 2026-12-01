"""PII-A1 regression: HMAC-signed URLs for uploaded documents.

Defense in depth: even if a signed URL leaks, it expires and is bound to a
single user. Tampering with any of (filename, user, expiration) invalidates
the signature.
"""
from __future__ import annotations

import time

from utils.signed_upload_url import sign_upload_url, verify_upload_signature


def test_signed_url_round_trip():
    url = sign_upload_url(filename="abcd1234.jpg", user_id="user-1", ttl=60)
    # Expected query keys present
    assert "u=user-1" in url
    assert "e=" in url
    assert "s=" in url

    qs = url.split("?", 1)[1]
    params = dict(p.split("=", 1) for p in qs.split("&"))
    assert verify_upload_signature(
        filename="abcd1234.jpg",
        user_id="user-1",
        expires=params["e"],
        signature=params["s"],
    ) is True


def test_signed_url_rejects_filename_tampering():
    url = sign_upload_url(filename="abcd1234.jpg", user_id="user-1", ttl=60)
    qs = url.split("?", 1)[1]
    params = dict(p.split("=", 1) for p in qs.split("&"))
    assert verify_upload_signature(
        filename="evilfile.jpg",  # ← tampered
        user_id="user-1",
        expires=params["e"],
        signature=params["s"],
    ) is False


def test_signed_url_rejects_user_tampering():
    url = sign_upload_url(filename="abcd1234.jpg", user_id="user-1", ttl=60)
    qs = url.split("?", 1)[1]
    params = dict(p.split("=", 1) for p in qs.split("&"))
    assert verify_upload_signature(
        filename="abcd1234.jpg",
        user_id="attacker",  # ← tampered
        expires=params["e"],
        signature=params["s"],
    ) is False


def test_signed_url_rejects_expired_token():
    expired_url = sign_upload_url(filename="abcd1234.jpg", user_id="user-1", ttl=-1)
    qs = expired_url.split("?", 1)[1]
    params = dict(p.split("=", 1) for p in qs.split("&"))
    assert verify_upload_signature(
        filename="abcd1234.jpg",
        user_id="user-1",
        expires=params["e"],
        signature=params["s"],
    ) is False


def test_signed_url_rejects_missing_signature():
    assert verify_upload_signature(
        filename="abcd1234.jpg",
        user_id="user-1",
        expires=str(int(time.time()) + 60),
        signature=None,
    ) is False
