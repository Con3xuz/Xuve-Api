import asyncio
import hashlib
import ipaddress
import logging
import os
import time
from collections import defaultdict, deque
from typing import Any

_startup_log = logging.getLogger(__name__)

from slowapi import Limiter
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

try:
    from redis.asyncio import Redis
    _REDIS_IMPORT_AVAILABLE = True
except ImportError:
    Redis = None  # type: ignore[assignment]
    _REDIS_IMPORT_AVAILABLE = False

_RATE_LIMIT_STORAGE_URI = os.environ.get("RATE_LIMIT_STORAGE_URI", "memory://")
_GLOBAL_RATE_REDIS_PREFIX = os.environ.get(
    "GLOBAL_RATE_REDIS_PREFIX",
    "omni:ratelimit:global",
)


def _trust_proxy_headers() -> bool:
    """Read at call time so tests / startup can flip the env var."""
    return os.environ.get("TRUST_PROXY_HEADERS", "false").lower() in ("true", "1", "yes")


def _extract_trusted_client_ip(request: Request) -> str:
    """
    Resolve the real client IP, trusting proxy headers ONLY when
    TRUST_PROXY_HEADERS is enabled (i.e. behind Nginx in production).

    Nginx is responsible for stripping/rewriting X-Forwarded-For via
    set_real_ip_from + real_ip_recursive, so the leftmost address here is the
    original client and not the docker bridge gateway. Without this fix every
    container request shares one bucket keyed on 172.17.0.1 — neutering the
    per-IP rate limit.
    """
    if _trust_proxy_headers():
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            candidate = forwarded.split(",")[0].strip()
            if candidate:
                try:
                    ipaddress.ip_address(candidate)
                    return candidate
                except ValueError:
                    pass
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            try:
                ipaddress.ip_address(real_ip)
                return real_ip
            except ValueError:
                pass
    if request.client:
        return request.client.host
    return "unknown"


def _slowapi_key_func(request: Request) -> str:
    return _extract_trusted_client_ip(request)


limiter = Limiter(
    key_func=_slowapi_key_func,
    storage_uri=_RATE_LIMIT_STORAGE_URI,
)

_GLOBAL_LIMIT = int(os.environ.get("GLOBAL_RATE_LIMIT", "200"))
_GLOBAL_WINDOW = int(os.environ.get("GLOBAL_RATE_WINDOW_SECONDS", "60"))
_CLEANUP_EVERY = 500

_HEALTH_PATHS = frozenset({"/api/health", "/api/", "/api/ready"})


def get_user_and_ip_rate_limit_key(request: Request) -> str:
    """Rate limit key using only validated identity from auth middleware, never raw JWT claims."""
    client_ip = _extract_trusted_client_ip(request)
    user_id = getattr(request.state, "user_id", None)
    if isinstance(user_id, str) and user_id.strip():
        return f"{client_ip}:{user_id.strip()}"
    return client_ip


def get_refresh_rate_limit_key(request: Request) -> str:
    """Rate limit key for the refresh endpoint: SHA-256 of the refresh token cookie."""
    refresh_token = request.cookies.get("refresh_token")
    if refresh_token:
        token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
        return f"refresh:{token_hash[:32]}"
    return _extract_trusted_client_ip(request)


class _SlidingWindowStore:
    """
    Sliding-window counter por IP. Cada entrada es un deque de timestamps.
    Se limpia automáticamente cada _CLEANUP_EVERY peticiones para evitar crecimiento
    ilimitado de memoria con IPs únicas (p.ej. ataques con IP spoofing).
    """

    def __init__(self, limit: int, window_seconds: int) -> None:
        self._limit = limit
        self._window = float(window_seconds)
        self._buckets: dict[str, deque] = defaultdict(deque)
        self._lock = asyncio.Lock()
        self._req_count = 0

    async def check_and_record(self, key: str) -> tuple[bool, int, int]:
        now = time.monotonic()
        cutoff = now - self._window

        async with self._lock:
            bucket = self._buckets[key]

            while bucket and bucket[0] < cutoff:
                bucket.popleft()

            count = len(bucket)
            if count >= self._limit:
                reset_in = max(1, int(bucket[0] - cutoff) + 1)
                return False, 0, reset_in

            bucket.append(now)
            remaining = self._limit - count - 1

            self._req_count += 1
            if self._req_count >= _CLEANUP_EVERY:
                self._req_count = 0
                stale = [k for k, v in self._buckets.items() if not v or v[-1] < cutoff]
                for k in stale:
                    del self._buckets[k]

            return True, remaining, int(self._window)


class _RedisSlidingWindowStore:
    _SLIDING_WINDOW_SCRIPT = """
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local window_seconds = tonumber(ARGV[4])

local cutoff = now_ms - window_ms
redis.call("ZREMRANGEBYSCORE", KEYS[1], 0, cutoff)
local count = redis.call("ZCARD", KEYS[1])

if count >= limit then
  local oldest = redis.call("ZRANGE", KEYS[1], 0, 0, "WITHSCORES")
  local retry_after = 1
  if oldest[2] then
    local oldest_ms = tonumber(oldest[2])
    local remaining_ms = window_ms - (now_ms - oldest_ms)
    if remaining_ms > 0 then
      retry_after = math.ceil(remaining_ms / 1000)
    end
  end
  return {0, 0, retry_after}
end

local seq = redis.call("INCR", KEYS[2])
local member = tostring(now_ms) .. "-" .. tostring(seq)
redis.call("ZADD", KEYS[1], now_ms, member)
redis.call("EXPIRE", KEYS[1], window_seconds + 1)
redis.call("EXPIRE", KEYS[2], window_seconds + 1)

local remaining = limit - count - 1
return {1, remaining, window_seconds}
"""

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: int,
        redis_url: str,
        key_prefix: str,
    ) -> None:
        self._limit = limit
        self._window_seconds = window_seconds
        self._window_ms = int(window_seconds * 1000)
        self._redis_url = redis_url
        self._key_prefix = key_prefix
        self._redis: Any | None = None
        self._init_lock = asyncio.Lock()

    async def _get_redis(self) -> Any:
        if self._redis is None:
            async with self._init_lock:
                if self._redis is None:
                    if Redis is None:
                        raise RuntimeError("redis package is not installed")
                    self._redis = Redis.from_url(
                        self._redis_url,
                        encoding="utf-8",
                        decode_responses=True,
                    )
        return self._redis

    def _keys_for_client(self, client_key: str) -> tuple[str, str]:
        suffix = hashlib.sha256(client_key.encode()).hexdigest()
        bucket_key = f"{self._key_prefix}:bucket:{suffix}"
        seq_key = f"{self._key_prefix}:seq:{suffix}"
        return bucket_key, seq_key

    async def check_and_record(self, key: str) -> tuple[bool, int, int]:
        redis = await self._get_redis()
        now_ms = int(time.time() * 1000)
        bucket_key, seq_key = self._keys_for_client(key)
        result = await redis.eval(
            self._SLIDING_WINDOW_SCRIPT,
            2,
            bucket_key,
            seq_key,
            now_ms,
            self._window_ms,
            self._limit,
            self._window_seconds,
        )
        allowed = bool(int(result[0]))
        remaining = int(result[1])
        retry_after = int(result[2])
        return allowed, remaining, retry_after

    async def healthcheck(self) -> dict[str, str]:
        try:
            redis = await self._get_redis()
            pong = await redis.ping()
            if pong:
                return {"status": "ok", "backend": "redis"}
        except Exception as exc:
            return {
                "status": "error",
                "backend": "redis",
                "error": exc.__class__.__name__,
            }
        return {"status": "error", "backend": "redis", "error": "NoPong"}


def _build_global_store() -> _SlidingWindowStore | _RedisSlidingWindowStore:
    _env = os.environ.get("ENVIRONMENT", "development").lower()
    _is_non_dev = _env != "development"

    if _RATE_LIMIT_STORAGE_URI.startswith(("redis://", "rediss://")):
        if not _REDIS_IMPORT_AVAILABLE:
            # Redis URI configured but package missing — always warn, CRITICAL outside dev
            _msg = (
                "RATE_LIMIT_STORAGE_URI apunta a Redis pero el paquete 'redis' no está instalado. "
                "Ejecute: pip install redis. "
                "El rate limiting cae a memoria en-proceso — NO distribuido, NO efectivo con múltiples workers."
            )
            if _is_non_dev:
                _startup_log.critical("rate_limiter.startup.redis_package_missing | env=%s | %s", _env, _msg)
            else:
                _startup_log.warning("rate_limiter.startup.redis_package_missing | env=%s | %s", _env, _msg)
        else:
            return _RedisSlidingWindowStore(
                limit=_GLOBAL_LIMIT,
                window_seconds=_GLOBAL_WINDOW,
                redis_url=_RATE_LIMIT_STORAGE_URI,
                key_prefix=_GLOBAL_RATE_REDIS_PREFIX,
            )
    elif _is_non_dev:
        # Non-Redis URI in a non-dev environment — rate limiting is not distributed
        _startup_log.critical(
            "rate_limiter.startup.memory_backend_in_non_dev | env=%s | "
            "RATE_LIMIT_STORAGE_URI='%s' no configura Redis. "
            "En-proceso sin distribución entre workers. "
            "Establezca RATE_LIMIT_STORAGE_URI=redis://<host>:6379/0 para entornos no-development.",
            _env,
            _RATE_LIMIT_STORAGE_URI,
        )

    return _SlidingWindowStore(_GLOBAL_LIMIT, _GLOBAL_WINDOW)


_store = _build_global_store()


async def get_global_rate_limit_backend_status() -> dict[str, str]:
    if isinstance(_store, _RedisSlidingWindowStore):
        return await _store.healthcheck()
    environment = os.environ.get("ENVIRONMENT", "development").lower()
    status = "ok" if environment != "production" else "degraded"
    error = "RATE_LIMIT_STORAGE_URI is not redis://"
    if _RATE_LIMIT_STORAGE_URI.startswith(("redis://", "rediss://")) and not _REDIS_IMPORT_AVAILABLE:
        status = "degraded" if environment != "production" else "error"
        error = "redis package is not installed"
    return {
        "status": status,
        "backend": "memory",
        "error": error,
    }


class GlobalRateLimitMiddleware:
    """
    Capa de protección global contra burst attacks.
    Actúa como guardia exterior (antes de CORS y SlowAPI) usando un
    algoritmo de ventana deslizante con backend Redis distribuido.
    Configurable via env vars:
      GLOBAL_RATE_LIMIT          (default: 200 req)
      GLOBAL_RATE_WINDOW_SECONDS (default: 60 s)
      RATE_LIMIT_STORAGE_URI     (redis://... recomendado en producción)
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        if request.url.path in _HEALTH_PATHS:
            await self.app(scope, receive, send)
            return

        client_ip = _extract_trusted_client_ip(request)

        try:
            allowed, remaining, retry_after = await _store.check_and_record(client_ip)
        except Exception:
            response = JSONResponse(
                status_code=503,
                content={"detail": "Rate limit backend unavailable"},
            )
            await response(scope, receive, send)
            return

        if not allowed:
            response = JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please slow down."},
                headers={
                    "X-RateLimit-Limit": str(_GLOBAL_LIMIT),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Window": str(_GLOBAL_WINDOW),
                    "Retry-After": str(retry_after),
                },
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
