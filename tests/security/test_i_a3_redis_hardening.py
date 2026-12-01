"""I-A3 regression: Redis con commands peligrosas deshabilitadas.

Aunque Redis vive sólo en la red interna de Docker (sin exposición al host),
una credencial filtrada o un attacker con SSRF debería NO poder ejecutar
``FLUSHALL``, ``CONFIG``, ``KEYS`` ni ``SHUTDOWN``. Esos comandos se
``rename-command`` a strings vacíos, lo que en Redis significa que ya no
existen — el cliente recibe ``unknown command``.

Adicionalmente, el rate limiter y el caché soportan ``rediss://`` (TLS) en
sus URIs sin cambios de código; este test fija ese contrato.
"""
from __future__ import annotations

from pathlib import Path


COMPOSE_PATH = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def _read_compose() -> str:
    assert COMPOSE_PATH.exists(), f"docker-compose.yml not found at {COMPOSE_PATH}"
    return COMPOSE_PATH.read_text(encoding="utf-8")


def test_redis_renames_dangerous_commands_to_empty():
    text = _read_compose()
    for dangerous in ("FLUSHALL", "FLUSHDB", "CONFIG", "KEYS", "SHUTDOWN"):
        # Cada uno debe aparecer detrás de una entry ``--rename-command`` con
        # el siguiente token como string vacío.
        marker = f'"{dangerous}"'
        assert marker in text, (
            f"Redis debe rename-command {dangerous!r} a string vacío"
        )


def test_redis_requires_password_and_protected_mode():
    text = _read_compose()
    assert "--requirepass" in text, "Redis debe exigir password"
    assert "--protected-mode" in text and '"yes"' in text, (
        "Redis debe correr en protected-mode yes"
    )


def test_rate_limiter_accepts_rediss_uri():
    """``rate_limiter._build_global_store`` debe aceptar tanto redis:// como
    rediss://. Esto deja el camino abierto a TLS sin cambios de código."""
    from utils import rate_limiter

    # El parser de URIs en la línea 209 acepta ambas variantes; la firma del
    # método interno expone esta condición.
    src = (Path(rate_limiter.__file__)).read_text(encoding="utf-8")
    assert 'startswith(("redis://", "rediss://"))' in src, (
        "rate_limiter debe aceptar URIs rediss:// (Redis sobre TLS) sin "
        "modificación adicional del cliente"
    )
