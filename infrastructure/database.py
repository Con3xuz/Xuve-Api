import os
import re
import ssl
from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base for PostgreSQL models."""


def _normalize_async_dsn(dsn: str) -> str:
    """Normalize postgres:// or postgresql:// URLs to postgresql+asyncpg://."""
    if dsn.startswith("postgres://"):
        dsn = "postgresql+asyncpg://" + dsn[len("postgres://") :]
    elif dsn.startswith("postgresql+psycopg2://"):
        dsn = "postgresql+asyncpg://" + dsn[len("postgresql+psycopg2://") :]
    elif dsn.startswith("postgresql://"):
        dsn = "postgresql+asyncpg://" + dsn[len("postgresql://") :]
    # asyncpg rejects libpq's ``sslmode=`` query parameter; map to ``ssl=``.
    dsn = re.sub(r"([?&])sslmode=([^&]*)", r"\1ssl=\2", dsn)
    return dsn


DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable is not set")
DATABASE_URL = _normalize_async_dsn(DATABASE_URL.strip())


# Sprint 5 — TLS verify-full hacia Postgres.
# ``DATABASE_SSL_MODE`` acepta los modos canónicos de libpq:
#   - disable     : sin TLS (solo dev local con DB en loopback)
#   - require     : exige TLS pero NO valida cert ni hostname (vulnerable
#                   a MITM con cert auto-firmado)
#   - verify-ca   : valida cadena contra una CA, NO el hostname
#   - verify-full : valida cadena Y que el CN/SAN del cert == host destino.
#                   Único modo seguro contra MITM. Default en producción.
#
# ``DATABASE_SSL_ROOT_CERT`` apunta al PEM de la CA root que firmó el cert
# del servidor Postgres. Si está vacío, ssl.create_default_context() usa
# el truststore del sistema (ca-certificates). En producción casi siempre
# se monta una CA privada — por eso lo dejamos como path explícito.
def _build_ssl_context() -> ssl.SSLContext | None:
    """Construye un SSLContext según ``DATABASE_SSL_MODE``.

    Devuelve ``None`` cuando no hay TLS o cuando se delega al string-form
    de asyncpg (modo ``require``). Para verify-ca/verify-full devolvemos
    siempre un context para tener control fino sobre el CA bundle.
    """
    require_ssl = os.getenv("DATABASE_REQUIRE_SSL", "false").lower() == "true"
    mode = os.getenv("DATABASE_SSL_MODE", "").lower().strip()

    # Backwards-compat: si ``DATABASE_REQUIRE_SSL=true`` pero no se especifica
    # un mode, asumimos verify-full (postura segura por defecto en prod).
    if require_ssl and not mode:
        mode = "verify-full"

    if mode in ("", "disable"):
        return None

    if mode == "require":
        # asyncpg interpreta ``ssl=require`` en el DSN sin SSLContext: cifra
        # el canal pero no valida cert. Lo manejamos vía URL, no aquí.
        return None

    if mode not in ("verify-ca", "verify-full"):
        raise RuntimeError(
            f"DATABASE_SSL_MODE='{mode}' inválido. "
            "Valores aceptados: disable | require | verify-ca | verify-full."
        )

    ca_path = os.getenv("DATABASE_SSL_ROOT_CERT", "").strip() or None
    if ca_path and not os.path.isfile(ca_path):
        raise RuntimeError(
            f"DATABASE_SSL_ROOT_CERT='{ca_path}' no existe. "
            "Monta el PEM de la CA root del servidor Postgres en el "
            "contenedor (ver docker-compose.yml: volumen "
            "/etc/ssl/postgres/ca.crt) antes de arrancar en modo "
            f"{mode}."
        )

    ctx = ssl.create_default_context(cafile=ca_path)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = mode == "verify-full"
    return ctx


# Si vamos a pasar SSLContext via connect_args, el DSN no debe llevar
# ``ssl=`` (asyncpg rechazaría el doble-config). Limpiamos ambas variantes.
def _strip_ssl_from_dsn(dsn: str) -> str:
    dsn = re.sub(r"([?&])ssl=[^&]*", r"\1", dsn)
    dsn = re.sub(r"([?&])sslmode=[^&]*", r"\1", dsn)
    dsn = re.sub(r"[?&]+$", "", dsn)
    dsn = re.sub(r"\?&", "?", dsn)
    return dsn


def _ensure_ssl_in_dsn(dsn: str) -> str:
    """Inyecta ``ssl=require`` solo cuando NO usamos SSLContext.

    Usado para el modo ``require`` (sin validación de cert) o cuando el
    operador define su propio ssl=... en el DSN.
    """
    require_ssl = os.getenv("DATABASE_REQUIRE_SSL", "false").lower() == "true"
    if not require_ssl:
        return dsn
    if "ssl=" in dsn or "sslmode=" in dsn:
        return dsn
    sep = "&" if "?" in dsn else "?"
    return f"{dsn}{sep}ssl=require"


_ssl_context = _build_ssl_context()
_engine_connect_args: dict[str, Any] = {}
if "pooler.supabase.com" in DATABASE_URL:
    _engine_connect_args["statement_cache_size"] = 0

if _ssl_context is not None:
    # verify-ca / verify-full: SSLContext nativo, sin ssl= en el DSN.
    DATABASE_URL = _strip_ssl_from_dsn(DATABASE_URL)
    _engine_connect_args["ssl"] = _ssl_context
else:
    # disable / require / no-tls: dejamos que el DSN lo dicte.
    DATABASE_URL = _ensure_ssl_in_dsn(DATABASE_URL)


engine: AsyncEngine = create_async_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    pool_timeout=30,
    pool_recycle=1800,
    echo=os.getenv("SQLALCHEMY_ECHO", "false").lower() == "true",
    connect_args=_engine_connect_args,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    autoflush=False,
    expire_on_commit=False,
)


# S-A7: Read replica router. El operador puede apuntar a una réplica
# streaming de Postgres con ``DATABASE_URL_READ``. El engine de lectura usa
# un pool dedicado (más conexiones, sin overflow porque las réplicas no
# escriben). Si la env var no está, ``read_engine`` apunta al engine
# principal — la sesión read-only solo es una optimización opt-in.
_READ_DATABASE_URL = os.getenv("DATABASE_URL_READ", "").strip()

if _READ_DATABASE_URL:
    _READ_DATABASE_URL = _normalize_async_dsn(_READ_DATABASE_URL)
    if _ssl_context is not None:
        _read_dsn = _strip_ssl_from_dsn(_READ_DATABASE_URL)
        _read_connect_args: dict[str, Any] = {"ssl": _ssl_context}
    else:
        _read_dsn = _ensure_ssl_in_dsn(_READ_DATABASE_URL)
        _read_connect_args = {}

    read_engine: AsyncEngine = create_async_engine(
        _read_dsn,
        pool_pre_ping=True,
        pool_size=15,
        max_overflow=10,
        pool_timeout=30,
        pool_recycle=1800,
        echo=os.getenv("SQLALCHEMY_ECHO", "false").lower() == "true",
        connect_args=_read_connect_args,
    )
    AsyncReadSessionLocal = async_sessionmaker(
        bind=read_engine,
        class_=AsyncSession,
        autoflush=False,
        expire_on_commit=False,
    )
else:
    read_engine = engine
    AsyncReadSessionLocal = AsyncSessionLocal


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session


async def get_async_read_session() -> AsyncGenerator[AsyncSession, None]:
    """Sesión read-only para hot paths que no requieren consistencia
    estricta (listados públicos de stores/products, dashboards). Cuando
    ``DATABASE_URL_READ`` está configurado, las queries golpean la réplica;
    si no, se reutiliza el engine de escritura sin penalizar el llamador.
    """
    async with AsyncReadSessionLocal() as session:
        yield session
