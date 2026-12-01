"""S-A7 regression: read replica router está cableado.

El módulo ``infrastructure.database`` expone ``read_engine`` y
``AsyncReadSessionLocal`` que apuntan a la réplica streaming cuando el
operador define ``DATABASE_URL_READ``. Si la env no existe, ambos caen
al engine principal de escritura — esto permite hacer rollout gradual:
empezar con el mismo engine, luego apuntar a la réplica sin tocar
código de aplicación.
"""
from __future__ import annotations

import importlib
import os


def _reload_db_module(read_url: str | None):
    """Reset env y recargar el módulo de DB para que tome la nueva config."""
    os.environ["DATABASE_URL"] = (
        "postgresql+asyncpg://postgres:postgres@localhost:5432/omni_security_test"
    )
    if read_url is None:
        os.environ.pop("DATABASE_URL_READ", None)
    else:
        os.environ["DATABASE_URL_READ"] = read_url

    # Importante: importar pero NO crear engines reales — recargamos solo para
    # leer la lógica condicional. Los engines no abren conexiones hasta que
    # se ejecuta una query.
    from infrastructure import database

    return importlib.reload(database)


def test_read_session_falls_back_to_main_engine_when_unset():
    db = _reload_db_module(None)
    assert db.read_engine is db.engine, (
        "Sin DATABASE_URL_READ, read_engine debe reusar el engine principal — "
        "esto evita penalizar deployments que aún no tienen réplica"
    )
    assert db.AsyncReadSessionLocal is db.AsyncSessionLocal


def test_read_session_uses_dedicated_engine_when_set():
    db = _reload_db_module(
        "postgresql+asyncpg://postgres:postgres@replica:5432/omni_db"
    )
    try:
        assert db.read_engine is not db.engine, (
            "Con DATABASE_URL_READ definido, read_engine debe ser un engine "
            "distinto que apunte a la réplica"
        )
        assert db.AsyncReadSessionLocal is not db.AsyncSessionLocal
    finally:
        # Limpiar para no contaminar otros tests
        os.environ.pop("DATABASE_URL_READ", None)
        importlib.reload(db)


def test_get_async_read_session_dependency_exists():
    db = _reload_db_module(None)
    assert hasattr(db, "get_async_read_session"), (
        "El módulo debe exponer get_async_read_session como dependency "
        "FastAPI para hot paths read-only"
    )


def test_compose_wires_database_url_read():
    from pathlib import Path

    compose = (
        Path(__file__).resolve().parents[2] / "docker-compose.yml"
    ).read_text(encoding="utf-8")
    assert "DATABASE_URL_READ=${DATABASE_URL_READ:-}" in compose, (
        "El backend service debe pasar DATABASE_URL_READ desde el .env "
        "(default vacío para mantener fallback al engine principal)"
    )
