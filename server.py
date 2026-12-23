"""
OMNI SuperApp API - PostgreSQL-only runtime
===========================================
FastAPI server using modular layered architecture (routes -> services -> repositories -> models).
"""

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# Add backend directory to Python path for imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from infrastructure.database import AsyncSessionLocal
from routes.admin_routes import router as admin_router
from routes.auth_routes import router as auth_router
from routes.chat_routes import router as chat_router
from routes.comercial_orders_routes import router as comercial_orders_router
from routes.geo_routes import router as geo_router
from routes.kyc_routes import router as kyc_router
from routes.market_routes import router as market_router
from routes.push_routes import notifications_router, router as push_router
from routes.service_routes import router as service_router
from routes.upload_routes import router as upload_router, uploads_router
from routes.wallet_routes import exchange_router, router as wallet_router
from routes.trust_routes import router as trust_router
from routes.webhook_routes import router as webhook_router
from realtime.ws_routes import router as ws_router
from utils.observability import (
    RequestContextMiddleware,
    configure_structured_logging,
    get_logger,
    log_event,
)
from utils.rate_limiter import (
    GlobalRateLimitMiddleware,
    get_global_rate_limit_backend_status,
    limiter,
)

class SecurityHeadersMiddleware:
    """Inyecta cabeceras de seguridad HTTP en cada respuesta del servidor."""

    def __init__(self, app: ASGIApp, *, dev_mode: bool = False) -> None:
        self.app = app
        # unsafe-inline is required by Swagger UI (dev only). Removed in production.
        style_src = b"style-src 'self' 'unsafe-inline'; " if dev_mode else b"style-src 'self'; "
        csp = (
            b"default-src 'self'; "
            b"img-src 'self' data: blob: https:; "
            + style_src +
            b"object-src 'none'; "
            b"base-uri 'self'; "
            b"frame-ancestors 'none'; "
            b"form-action 'self'"
        )
        self._headers: list[tuple[bytes, bytes]] = [
            (b"strict-transport-security", b"max-age=31536000; includeSubDomains; preload"),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"content-security-policy", csp),
            (b"referrer-policy", b"strict-origin-when-cross-origin"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
            (b"cross-origin-opener-policy", b"same-origin"),
            (b"cross-origin-resource-policy", b"same-site"),
            (b"x-permitted-cross-domain-policies", b"none"),
        ]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send(message: dict) -> None:
            if message["type"] == "http.response.start":
                existing_names = {h[0].lower() for h in message.get("headers", [])}
                extra = [(n, v) for n, v in self._headers if n not in existing_names]
                if extra:
                    message = {**message, "headers": list(message.get("headers", [])) + extra}
            await send(message)

        await self.app(scope, receive, _send)


APP_VERSION = "2.0"
APP_STARTED_AT = datetime.now(timezone.utc)
SERVICE_NAME = os.environ.get("OBS_SERVICE_NAME", "omni-superapp-backend")

configure_structured_logging()
logger = get_logger(__name__)

_MAINTENANCE_INTERVAL_SECONDS = int(
    os.environ.get("MAINTENANCE_INTERVAL_SECONDS", str(6 * 3600))
)


async def _run_maintenance() -> None:
    """Execute all periodic maintenance tasks once."""
    from application.services.maintenance_service import (
        archive_old_audit_logs,
        cleanup_quarantine_files,
    )
    from infrastructure.database import AsyncSessionLocal
    from routes.upload_routes import QUARANTINE_DIR

    try:
        deleted = await cleanup_quarantine_files(QUARANTINE_DIR)
        log_event(logger, "maintenance.quarantine.done", files_deleted=deleted)
    except Exception:
        logger.exception("maintenance.quarantine.error")

    try:
        async with AsyncSessionLocal() as session:
            archived = await archive_old_audit_logs(session)
        log_event(logger, "maintenance.audit_archive.done", rows_archived=archived)
    except Exception:
        logger.exception("maintenance.audit_archive.error")


async def _maintenance_loop() -> None:
    """Background task: run maintenance immediately, then every MAINTENANCE_INTERVAL_SECONDS."""
    await _run_maintenance()
    while True:
        await asyncio.sleep(_MAINTENANCE_INTERVAL_SECONDS)
        await _run_maintenance()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # ── Firebase Admin SDK (FCM push notifications) ───────────────────────
    _firebase_creds = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "")
    if _firebase_creds:
        try:
            import firebase_admin  # noqa: PLC0415
            from firebase_admin import credentials  # noqa: PLC0415
            if not firebase_admin._apps:
                cred = credentials.Certificate(_firebase_creds)
                firebase_admin.initialize_app(cred)
                log_event(logger, "firebase.initialized")
        except Exception as _fb_exc:
            log_event(logger, "firebase.init_failed", error=str(_fb_exc))
    else:
        log_event(logger, "firebase.skipped", reason="FIREBASE_SERVICE_ACCOUNT_JSON not set")

    task = asyncio.create_task(_maintenance_loop())
    log_event(logger, "maintenance.scheduler.started", interval_seconds=_MAINTENANCE_INTERVAL_SECONDS)
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        log_event(logger, "maintenance.scheduler.stopped")


_is_dev = os.environ.get("ENVIRONMENT", "development") == "development"

# ── CSP: unsafe-inline only in dev (Swagger UI requires it). Removed in production. ──
_CSP_STYLE_SRC = b"style-src 'self' 'unsafe-inline'; " if _is_dev else b"style-src 'self'; "

app = FastAPI(
    title="OMNI SuperApp API",
    version=APP_VERSION,
    docs_url="/docs" if _is_dev else None,
    openapi_url="/openapi.json" if _is_dev else None,
    lifespan=_lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(RequestContextMiddleware)

app.include_router(admin_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(geo_router, prefix="/api")
app.include_router(wallet_router, prefix="/api")
app.include_router(exchange_router, prefix="/api")
app.include_router(service_router, prefix="/api")
app.include_router(market_router, prefix="/api")
app.include_router(comercial_orders_router, prefix="/api")
app.include_router(kyc_router, prefix="/api")
app.include_router(chat_router, prefix="/api")
app.include_router(upload_router, prefix="/api")    # POST /api/upload/image
app.include_router(uploads_router, prefix="/api")  # GET  /api/uploads/{filename}
app.include_router(push_router, prefix="/api")     # POST /api/push/token
app.include_router(notifications_router, prefix="/api")  # GET /api/notifications
app.include_router(trust_router, prefix="/api")    # POST /api/trust/...  (ratings, disputes, strikes)
app.include_router(webhook_router, prefix="/api")  # POST /api/webhook/payment/pago-movil
app.include_router(ws_router)                      # WS   /ws/chat/{id}  /ws/notifications

_admin_panel_dir = Path(__file__).resolve().parent / "admin_panel"
if _admin_panel_dir.is_dir():
    @app.get("/admin", include_in_schema=False)
    async def admin_panel_index():
        return FileResponse(str(_admin_panel_dir / "index.html"))

    app.mount(
        "/admin",
        StaticFiles(directory=str(_admin_panel_dir), html=True),
        name="admin_panel",
    )


async def _database_readiness_check() -> dict[str, str]:
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception as exc:
        logger.exception(
            "health.readiness.database_error",
            extra={
                "extra_fields": {
                    "event": "health.readiness.database_error",
                    "error_type": exc.__class__.__name__,
                }
            },
        )
        return {"status": "error", "error": exc.__class__.__name__}


async def evaluate_readiness() -> dict[str, Any]:
    database_check = await _database_readiness_check()
    rate_limit_backend_check = await get_global_rate_limit_backend_status()
    readiness_status = (
        "ready"
        if database_check["status"] == "ok" and rate_limit_backend_check["status"] == "ok"
        else "degraded"
    )
    payload: dict[str, Any] = {
        "status": readiness_status,
        "service": SERVICE_NAME,
        "version": APP_VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "checks": {
            "database": database_check,
            "rate_limiter": rate_limit_backend_check,
        },
    }
    log_event(
        logger,
        "health.readiness.checked",
        readiness_status=readiness_status,
        database_status=database_check["status"],
        rate_limiter_status=rate_limit_backend_check["status"],
    )
    return payload


@app.get("/api/")
async def root():
    return {"message": "OMNI SuperApp API", "status": "online"}


@app.get("/api/health")
async def health_check():
    return {"status": "healthy"}


@app.get("/api/ready")
async def readiness_check():
    readiness = await evaluate_readiness()
    if readiness["status"] == "ready":
        return JSONResponse(status_code=200, content={"status": "ok"})
    return JSONResponse(status_code=503, content={"status": "degraded"})


_PRODUCTION_ORIGIN = "https://app.omnisuperapp.com"

_cors_origins: list[str] = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", "").split(",")
    if o.strip()
] or [_PRODUCTION_ORIGIN]

if not _is_dev:
    _unsafe_origins = [o for o in _cors_origins if not o.startswith("https://")]
    if _unsafe_origins:
        logger.warning(
            "cors.insecure_origins_in_production",
            extra={
                "extra_fields": {
                    "event": "cors.insecure_origins_in_production",
                    "origins": _unsafe_origins,
                    "warning": "Non-HTTPS CORS origins detected in non-development environment.",
                }
            },
        )

_trusted_hosts: list[str] = [
    o.replace("https://", "").replace("http://", "").split("/")[0]
    for o in _cors_origins
]
for _extra_host in os.environ.get("ALLOWED_HOSTS", "").split(","):
    _host = _extra_host.strip()
    if _host and _host not in _trusted_hosts:
        _trusted_hosts.append(_host)
_render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
if _render_host and _render_host not in _trusted_hosts:
    _trusted_hosts.append(_render_host)
if os.environ.get("RENDER", "").strip().lower() == "true" and "*.onrender.com" not in _trusted_hosts:
    _trusted_hosts.append("*.onrender.com")
# 127.0.0.1 is always trusted: required for Docker HEALTHCHECK and internal probes.
# This does not weaken security because 127.0.0.1 is not reachable from outside the container.
for _internal in ("127.0.0.1", "127.0.0.1:8000"):
    if _internal not in _trusted_hosts:
        _trusted_hosts.append(_internal)
if _is_dev:
    _trusted_hosts += ["localhost", "testclient", "testserver"]
    # En modo dev, también añadir el hostname sin puerto de cada origen LAN
    # para que TrustedHostMiddleware acepte el Host header del teléfono
    # (ej: "192.168.101.3" desde "http://192.168.101.3:8081")
    for _o in _cors_origins:
        _bare = (
            _o.replace("https://", "").replace("http://", "").replace("exp://", "")
            .split(":")[0].split("/")[0]
        )
        if _bare and _bare not in _trusted_hosts:
            _trusted_hosts.append(_bare)


class _HealthExemptTrustedHostMiddleware:
    """Delegate to TrustedHostMiddleware except for internal /api/health probes."""

    def __init__(self, app: ASGIApp, allowed_hosts: list[str]) -> None:
        self._inner = TrustedHostMiddleware(app, allowed_hosts=allowed_hosts)
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http" and scope.get("path") == "/api/health":
            await self._app(scope, receive, send)
            return
        await self._inner(scope, receive, send)


app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=_cors_origins,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "Idempotency-Key", "X-MFA-Token", "X-Refresh-Token"],
)
# Outermost layers — execution order (request): Security → TrustedHost → GlobalRateLimit → CORS → ...
app.add_middleware(GlobalRateLimitMiddleware)
app.add_middleware(_HealthExemptTrustedHostMiddleware, allowed_hosts=_trusted_hosts)
app.add_middleware(SecurityHeadersMiddleware, dev_mode=_is_dev)
