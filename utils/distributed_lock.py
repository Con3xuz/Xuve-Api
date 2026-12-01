"""Lock distribuido sobre Redis para tareas idempotentes que corren en
múltiples workers (M-A4).

Implementación ``SET NX EX`` con liberación segura vía script Lua que valida
el dueño antes de borrar la clave. Si Redis no está configurado o no
responde, el lock degrada a ``True`` con una advertencia para que las
rutinas no queden bloqueadas en entornos de desarrollo.
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from typing import Any

_logger = logging.getLogger(__name__)

_REDIS_URL = os.environ.get("RATE_LIMIT_STORAGE_URI", "")
_redis: Any | None = None
_redis_lock = asyncio.Lock()

_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
"""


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
            from redis.asyncio import Redis as _Redis  # noqa: PLC0415

            _redis = _Redis.from_url(
                _REDIS_URL, encoding="utf-8", decode_responses=True
            )
            return _redis
        except ImportError:
            _logger.warning("distributed_lock.redis_unavailable")
            return None


@asynccontextmanager
async def acquire(name: str, ttl_seconds: int = 30):
    """Try to acquire a distributed lock. Yields ``True`` if held, else ``False``.

    Usage::

        async with acquire("cron:expire_stale", ttl_seconds=60) as got:
            if not got:
                return  # otra réplica ya está corriendo
            await do_work()
    """
    redis = await _get_redis()
    if redis is None:
        # En desarrollo / sin Redis, no podemos coordinar entre procesos.
        # Permitimos correr y advertimos para que no se ignore en producción.
        _logger.warning(
            "distributed_lock.no_redis",
            extra={"extra_fields": {"lock_name": name}},
        )
        yield True
        return

    token = secrets.token_hex(16)
    key = f"omni:lock:{name}"
    acquired = False
    try:
        acquired = bool(
            await redis.set(key, token, nx=True, ex=max(int(ttl_seconds), 1))
        )
        yield acquired
    finally:
        if acquired:
            try:
                await redis.eval(_RELEASE_SCRIPT, 1, key, token)
            except Exception as exc:  # noqa: BLE001
                _logger.warning(
                    "distributed_lock.release_failed",
                    extra={"extra_fields": {"lock_name": name, "error": str(exc)}},
                )
