"""S-A1: caché Redis para listados de alta lectura.

Diseño:
  - Si ``CACHE_REDIS_URL`` está configurado y el paquete ``redis`` está
    instalado, usamos Redis con ``SETEX`` (TTL automático) y ``SCAN`` para
    invalidación por prefijo. Nota: NO usamos ``KEYS``, porque el hardening
    de I-A3 lo deshabilita.
  - Si la env no está configurada (tests, dev), caemos a un caché en
    memoria con TTL por entrada. El contrato es idéntico — los callers no
    necesitan saber qué backend está activo.

  La invalidación es por prefijo: ``market:stores:`` invalida todos los
  listados parametrizados (activos, limit, etc.) en una sola llamada.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

try:
    from redis.asyncio import Redis as _RedisAsync  # type: ignore[import-not-found]

    _REDIS_AVAILABLE = True
except ImportError:  # pragma: no cover
    _RedisAsync = None  # type: ignore[assignment]
    _REDIS_AVAILABLE = False


class _MemoryCache:
    """Backend en proceso (un solo worker). Útil para tests y dev."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[float, Any]] = {}

    async def get(self, key: str) -> Any | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at < time.time():
            self._store.pop(key, None)
            return None
        return value

    async def set(self, key: str, value: Any, ttl: int) -> None:
        self._store[key] = (time.time() + max(1, ttl), value)

    async def delete_prefix(self, prefix: str) -> None:
        for key in list(self._store):
            if key.startswith(prefix):
                self._store.pop(key, None)

    async def clear(self) -> None:
        self._store.clear()


class _RedisCache:
    """Backend Redis distribuido — apto para múltiples workers."""

    def __init__(self, url: str) -> None:
        if _RedisAsync is None:  # pragma: no cover
            raise RuntimeError("redis package not installed")
        self._url = url
        self._client: Any | None = None

    async def _get_client(self) -> Any:
        if self._client is None:
            self._client = _RedisAsync.from_url(
                self._url,
                encoding="utf-8",
                decode_responses=True,
            )
        return self._client

    async def get(self, key: str) -> Any | None:
        client = await self._get_client()
        raw = await client.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    async def set(self, key: str, value: Any, ttl: int) -> None:
        client = await self._get_client()
        payload = json.dumps(value, default=str)
        await client.setex(key, max(1, ttl), payload)

    async def delete_prefix(self, prefix: str) -> None:
        client = await self._get_client()
        # SCAN+DEL — evita KEYS que está deshabilitado por --rename-command
        async for key in client.scan_iter(match=f"{prefix}*"):
            await client.delete(key)


def _build_cache() -> _MemoryCache | _RedisCache:
    url = os.environ.get("CACHE_REDIS_URL", "").strip()
    if url and _REDIS_AVAILABLE:
        return _RedisCache(url)
    return _MemoryCache()


_cache: _MemoryCache | _RedisCache = _build_cache()
DEFAULT_TTL_SECONDS: int = int(os.environ.get("CACHE_TTL_SECONDS", "60"))


async def cache_get(key: str) -> Any | None:
    return await _cache.get(key)


async def cache_set(key: str, value: Any, ttl: int = DEFAULT_TTL_SECONDS) -> None:
    await _cache.set(key, value, ttl)


async def cache_invalidate_prefix(prefix: str) -> None:
    await _cache.delete_prefix(prefix)


async def cache_get_or_set(
    key: str,
    factory: Callable[[], Awaitable[Any]],
    *,
    ttl: int = DEFAULT_TTL_SECONDS,
) -> Any:
    cached = await cache_get(key)
    if cached is not None:
        return cached
    value = await factory()
    await cache_set(key, value, ttl)
    return value


async def cache_clear_for_tests() -> None:
    """Helper sólo para tests — vacía el caché en memoria. Si el backend
    es Redis, se invalida con prefijo vacío (no recomendado en prod)."""
    if isinstance(_cache, _MemoryCache):
        await _cache.clear()
    else:  # pragma: no cover
        await _cache.delete_prefix("")
