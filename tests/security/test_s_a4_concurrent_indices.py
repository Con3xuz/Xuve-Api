"""S-A4 regression: la migración de índices usa CREATE INDEX CONCURRENTLY.

Una migración que cree índices con un ``CREATE INDEX`` regular bloquea las
escrituras de la tabla mientras dura — inaceptable bajo 10k usuarios. La
única forma segura es ``CONCURRENTLY``, que requiere correr fuera de una
transacción (``autocommit_block``) y permite IF NOT EXISTS para idempotencia.
"""
from __future__ import annotations

from pathlib import Path

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "x4d5e6f7a8b9_perf_concurrent_indices.py"
)


def _read() -> str:
    assert MIGRATION.exists(), f"Missing migration: {MIGRATION}"
    return MIGRATION.read_text(encoding="utf-8")


def test_migration_uses_create_index_concurrently():
    text = _read()
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS" in text, (
        "La migración debe usar CREATE INDEX CONCURRENTLY IF NOT EXISTS"
    )
    # Y NUNCA un CREATE INDEX bloqueante. Restringimos la búsqueda a las
    # SQL strings reales (delimitadas por comillas) para evitar capturar
    # menciones del docstring/comentarios.
    import re

    sql_create_keywords = re.findall(
        r"""['"]CREATE\s+INDEX\s+(\w+)""", text
    )
    non_concurrent = [
        keyword for keyword in sql_create_keywords if keyword != "CONCURRENTLY"
    ]
    assert not non_concurrent, (
        f"La migración no puede usar CREATE INDEX no-CONCURRENTLY "
        f"(encontrado: {non_concurrent}): bloquea escrituras en producción"
    )


def test_migration_uses_autocommit_block():
    text = _read()
    assert "autocommit_block" in text, (
        "CREATE INDEX CONCURRENTLY no puede correr dentro de una "
        "transacción — la migración debe envolverlo en autocommit_block"
    )


def test_migration_targets_expected_hot_paths():
    text = _read()
    expected_pairs = (
        ("users", "phone"),
        ("users", "cedula_last4"),
        ("services", "status"),
        ("service_disputes", "complainant_id"),
        ("orders", "client_id"),
        ("orders", "store_id"),
        ("delivery_assignments", "driver_id"),
    )
    for table, column in expected_pairs:
        assert table in text and column in text, (
            f"La migración debe indexar {table}.{column}"
        )


def test_migration_chains_to_optimistic_version():
    text = _read()
    assert 'down_revision: Union[str, Sequence[str], None] = "x2c3d4e5f6a7"' in text, (
        "La migración debe encadenar a x2c3d4e5f6a7 (optimistic version)"
    )
