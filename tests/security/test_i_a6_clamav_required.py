"""I-A6 regression: ClamAV es obligatorio en producción y los uploads
fallan cerrado cuando el escáner no está disponible.

El handler de uploads (``upload_routes._av_scan``) ya implementa el
contrato fail-closed: si ``AV_REQUIRED=true`` y clamd no responde,
levanta ``HTTPException(503)``. Lo que aseguramos aquí es que:

1. El compose define el servicio ``clamav`` y lo conecta como dependencia
   del backend.
2. El backend recibe ``CLAMD_HOST=clamav`` y ``AV_REQUIRED=true`` por
   default — un operador que olvide ajustar el ``.env`` aún corre con
   antivirus obligatorio.
3. ``upload_routes._av_scan`` exige clamd cuando ``AV_REQUIRED`` está
   habilitado, sin importar la causa de la falla (host vacío, paquete
   ausente, conexión rechazada).
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException


COMPOSE_PATH = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def _read_compose() -> str:
    assert COMPOSE_PATH.exists(), f"docker-compose.yml not found at {COMPOSE_PATH}"
    return COMPOSE_PATH.read_text(encoding="utf-8")


def test_compose_defines_clamav_service():
    text = _read_compose()
    assert "  clamav:" in text, "El servicio clamav debe existir en docker-compose.yml"
    assert "image: clamav/clamav" in text, (
        "El servicio clamav debe usar la imagen oficial clamav/clamav"
    )
    # ClamAV NO publica puerto al host (sólo expose dentro de la red)
    assert "expose:" in text and '"3310"' in text, (
        "clamav debe ``expose`` 3310 (no ``ports``) — solo accesible desde "
        "la red interna de Docker"
    )


def test_backend_environment_enforces_av_required():
    text = _read_compose()
    assert "CLAMD_HOST=${CLAMD_HOST:-clamav}" in text, (
        "El backend debe tener CLAMD_HOST defaulteando al servicio clamav"
    )
    assert "AV_REQUIRED=${AV_REQUIRED:-true}" in text, (
        "AV_REQUIRED debe defaultear a true — fail-closed por defecto"
    )


def test_av_scan_raises_503_when_required_and_host_missing():
    """Cuando ``AV_REQUIRED=true`` y CLAMD_HOST está vacío, ningún upload
    pasa: la función levanta HTTP 503 antes de tocar el filesystem público.
    """
    # Necesitamos recargar el módulo para que tome las env vars del test
    os.environ["AV_REQUIRED"] = "true"
    os.environ["CLAMD_HOST"] = ""

    import importlib

    from routes import upload_routes
    importlib.reload(upload_routes)

    try:
        with pytest.raises(HTTPException) as exc:
            upload_routes._av_scan("/tmp/anything.png")
        assert exc.value.status_code == 503
        assert "AV" in (exc.value.detail or "").upper() or "CLAMD" in (exc.value.detail or "").upper()
    finally:
        # Restaurar para que otros tests no vean este estado
        os.environ.pop("AV_REQUIRED", None)
        os.environ.pop("CLAMD_HOST", None)
        importlib.reload(upload_routes)


def test_av_scan_raises_503_when_required_and_pyclamd_missing():
    """Si ``AV_REQUIRED=true`` y el paquete ``pyclamd`` no está instalado,
    también caemos cerrado con 503."""
    os.environ["AV_REQUIRED"] = "true"
    os.environ["CLAMD_HOST"] = "clamav"

    import importlib
    import sys

    from routes import upload_routes
    importlib.reload(upload_routes)

    # Simulamos ImportError forzando que ``import pyclamd`` falle
    saved = sys.modules.pop("pyclamd", None)
    sys.modules["pyclamd"] = None  # type: ignore[assignment]
    try:
        with pytest.raises(HTTPException) as exc:
            upload_routes._av_scan("/tmp/anything.png")
        assert exc.value.status_code == 503
    finally:
        if saved is not None:
            sys.modules["pyclamd"] = saved
        else:
            sys.modules.pop("pyclamd", None)
        os.environ.pop("AV_REQUIRED", None)
        os.environ.pop("CLAMD_HOST", None)
        importlib.reload(upload_routes)
