"""TOTP anti-replay guard (RFC 6238 §5.2 recommendation).

Each TOTP code is valid for a window of ±1 step = 90 seconds.
Without replay protection the same code can be submitted multiple
times within that window.  This module ensures each (user_id, otp)
pair is accepted at most once per window.

Backend priority:
  1. Redis  — distributed, safe with Gunicorn multi-worker deployments.
  2. In-process OrderedDict — single-worker fallback; logs a warning.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import OrderedDict
from typing import Any

_logger = logging.getLogger(__name__)

_REDIS_URL: str = os.environ.get("RATE_LIMIT_STORAGE_URI", "")
_TTL_SECONDS: int = 91  # slightly over the 90-second TOTP replay window

_KEY_PREFIX = "omni:totp:used"

# ── In-process fallback ──────────────────────────────────────────────────────
_MAX_ENTRIES = 10_000
_store: OrderedDict[str, float] = OrderedDict()
_store_lock = asyncio.Lock()
_warned_memory: bool = False


async def _memory_exists(key: str) -> bool:
    now = time.monotonic()
    async with _store_lock:
        ts = _store.get(key)
        if ts is None:
            return False
        if now - ts > _TTL_SECONDS:
            del _store[key]
            return False
        return True


async def _memory_set(key: str) -> None:
    now = time.monotonic()
    async with _store_lock:
        expired = [k for k, t in _store.items() if now - t > _TTL_SECONDS]
        for k in expired:
            del _store[k]
        while len(_store) >= _MAX_ENTRIES:
            _store.popitem(last=False)
        _store[key] = now


# ── Redis client (lazy init) ─────────────────────────────────────────────────
_redis: Any | None = None
_redis_lock = asyncio.Lock()


async def _get_redis() -> Any | None:
    global _redis
    if not _REDIS_URL.startswith(("redis://", "rediss://")):
        return None
    if _redis is not None:
        return _redis
    async with _redis_lock:
        if _redis is not None:
            return _redis
        try:
            from redis.asyncio import Redis as _Redis
            _redis = _Redis.from_url(_REDIS_URL, encoding="utf-8", decode_responses=True)
            return _redis
        except ImportError:
            _logger.warning(
                "totp_guard.redis_unavailable",
                extra={
                    "extra_fields": {
                        "event": "totp_guard.redis_unavailable",
                        "reason": "redis package not installed; falling back to in-process store",
                    }
                },
            )
            return None


# ── Public API ───────────────────────────────────────────────────────────────

async def is_totp_replay(user_id: str, otp: str) -> bool:
    """Return True if this OTP was already consumed by user_id within the replay window."""
    key = f"{_KEY_PREFIX}:{user_id}:{otp}"
    redis = await _get_redis()
    if redis is not None:
        try:
            return bool(await redis.exists(key))
        except Exception as exc:
            _logger.warning(
                "totp_guard.redis_check_failed",
                extra={"extra_fields": {"event": "totp_guard.redis_check_failed", "error": str(exc)}},
            )
    global _warned_memory
    if not _warned_memory:
        _warned_memory = True
        _logger.warning(
            "totp_guard.using_memory_fallback",
            extra={
                "extra_fields": {
                    "event": "totp_guard.using_memory_fallback",
                    "warning": "In-process TOTP replay store is not safe with multiple Gunicorn workers.",
                }
            },
        )
    return await _memory_exists(key)


async def mark_totp_used(user_id: str, otp: str) -> None:
    """Record that user_id has consumed this OTP code."""
    key = f"{_KEY_PREFIX}:{user_id}:{otp}"
    redis = await _get_redis()
    if redis is not None:
        try:
            await redis.set(key, "1", ex=_TTL_SECONDS)
            return
        except Exception as exc:
            _logger.warning(
                "totp_guard.redis_set_failed",
                extra={"extra_fields": {"event": "totp_guard.redis_set_failed", "error": str(exc)}},
            )
    await _memory_set(key)
