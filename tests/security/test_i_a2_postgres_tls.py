"""I-A2 + Sprint 5 regression: Postgres exige TLS en tránsito con verify-full.

Garantías:
1. ``docker-compose.yml`` arranca ``postgres`` con ``ssl=on`` y monta el
   directorio de certificados como read-only.
2. El backend recibe ``DATABASE_SSL_MODE=verify-full`` y un
   ``DATABASE_SSL_ROOT_CERT`` apuntando al CA root montado en el contenedor.
3. ``infrastructure.database._ensure_ssl_in_dsn`` añade ``ssl=require`` si
   el operador degrada el modo a ``require`` (sin SSLContext).
4. ``infrastructure.database._build_ssl_context`` produce un SSLContext con
   ``check_hostname=True`` y ``CERT_REQUIRED`` para verify-full.
"""
from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest


COMPOSE_PATH = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def _read_compose() -> str:
    assert COMPOSE_PATH.exists(), f"docker-compose.yml not found at {COMPOSE_PATH}"
    return COMPOSE_PATH.read_text(encoding="utf-8")


def test_postgres_command_enables_ssl():
    text = _read_compose()
    # Buscamos el bloque ``command`` del servicio db
    assert "ssl=on" in text, "postgres debe arrancar con ssl=on"
    assert "ssl_min_protocol_version=TLSv1.2" in text, (
        "postgres debe rechazar TLS < 1.2"
    )
    assert "/etc/ssl/postgres:ro" in text, (
        "Los certificados de postgres deben estar montados read-only"
    )


def test_backend_dsn_requires_ssl():
    text = _read_compose()
    # El DATABASE_URL que recibe el backend ya no lleva ssl=require: el TLS
    # se inyecta vía SSLContext basado en DATABASE_SSL_MODE=verify-full.
    assert "DATABASE_URL=postgresql+asyncpg://" in text
    assert "DATABASE_REQUIRE_SSL=${DATABASE_REQUIRE_SSL:-true}" in text, (
        "DATABASE_REQUIRE_SSL debe defaultear a true en producción"
    )
    assert "DATABASE_SSL_MODE=${DATABASE_SSL_MODE:-verify-full}" in text, (
        "DATABASE_SSL_MODE debe defaultear a verify-full (Sprint 5)"
    )
    assert "DATABASE_SSL_ROOT_CERT" in text, (
        "El backend debe recibir la ruta del CA root para verify-full"
    )
    assert "/etc/ssl/postgres/ca.crt" in text, (
        "El CA root de Postgres debe montarse en /etc/ssl/postgres/ca.crt"
    )


def test_database_module_injects_ssl_when_required():
    """``_ensure_ssl_in_dsn`` añade ssl=require al DSN si la env lo exige
    y el operador no lo puso explícitamente."""
    from infrastructure import database as db_module

    # Caso 1: env exige SSL y DSN no lo tiene → se inyecta
    os.environ["DATABASE_REQUIRE_SSL"] = "true"
    dsn = db_module._ensure_ssl_in_dsn("postgresql+asyncpg://u:p@h/d")
    assert dsn.endswith("?ssl=require"), dsn

    # Caso 2: env exige SSL pero el DSN ya lo trae → no se duplica
    dsn2 = db_module._ensure_ssl_in_dsn("postgresql+asyncpg://u:p@h/d?ssl=require")
    assert dsn2.count("ssl=") == 1, dsn2

    # Caso 3: env no exige SSL → DSN intacto
    os.environ["DATABASE_REQUIRE_SSL"] = "false"
    dsn3 = db_module._ensure_ssl_in_dsn("postgresql+asyncpg://u:p@h/d")
    assert "ssl=" not in dsn3, dsn3

    # Cleanup
    os.environ.pop("DATABASE_REQUIRE_SSL", None)


def test_database_module_strips_ssl_when_using_context(tmp_path):
    """Cuando DATABASE_SSL_MODE=verify-* el módulo debe usar SSLContext y
    eliminar ssl=/sslmode= del DSN para no chocar con asyncpg."""
    from infrastructure import database as db_module

    dsn_clean = db_module._strip_ssl_from_dsn(
        "postgresql+asyncpg://u:p@h/d?ssl=require&pool_size=5"
    )
    assert "ssl=" not in dsn_clean, dsn_clean
    assert "pool_size=5" in dsn_clean

    dsn_clean2 = db_module._strip_ssl_from_dsn(
        "postgresql+asyncpg://u:p@h/d?sslmode=verify-full"
    )
    assert "ssl" not in dsn_clean2, dsn_clean2


def test_build_ssl_context_verify_full_requires_ca(tmp_path, monkeypatch):
    """verify-full exige que la CA root exista en disco; si no, fail-closed."""
    from infrastructure import database as db_module

    monkeypatch.setenv("DATABASE_REQUIRE_SSL", "true")
    monkeypatch.setenv("DATABASE_SSL_MODE", "verify-full")
    monkeypatch.setenv("DATABASE_SSL_ROOT_CERT", "/nonexistent/ca.crt")

    with pytest.raises(RuntimeError, match="DATABASE_SSL_ROOT_CERT"):
        db_module._build_ssl_context()


def test_build_ssl_context_verify_full_uses_system_truststore(monkeypatch):
    """Sin CA path explícito, verify-full cae al truststore del sistema y
    sigue activando ``check_hostname`` + ``CERT_REQUIRED``."""
    import ssl as ssl_mod
    from infrastructure import database as db_module

    monkeypatch.setenv("DATABASE_REQUIRE_SSL", "true")
    monkeypatch.setenv("DATABASE_SSL_MODE", "verify-full")
    monkeypatch.delenv("DATABASE_SSL_ROOT_CERT", raising=False)

    ctx = db_module._build_ssl_context()
    assert ctx is not None
    assert ctx.check_hostname is True
    assert ctx.verify_mode == ssl_mod.CERT_REQUIRED


def test_build_ssl_context_invalid_mode_raises(monkeypatch):
    """Un DATABASE_SSL_MODE desconocido debe abortar el arranque."""
    from infrastructure import database as db_module

    monkeypatch.setenv("DATABASE_REQUIRE_SSL", "true")
    monkeypatch.setenv("DATABASE_SSL_MODE", "verify-trustme")

    with pytest.raises(RuntimeError, match="inválido"):
        db_module._build_ssl_context()
