"""I-A5 regression: requirements-prod.txt no embarca herramientas de dev.

La imagen de producción instala estrictamente las dependencias necesarias
para servir tráfico. Cualquier paquete que sólo se usa en CI/desarrollo
(pytest, black, flake8, mypy, isort, pre-commit, pyflakes, pycodestyle,
mccabe, pytokens) NO debe estar en ``requirements-prod.txt``. El Dockerfile
debe instalar este archivo, no el general.
"""
from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROD_REQS = BACKEND_ROOT / "requirements-prod.txt"
DEV_REQS = BACKEND_ROOT / "requirements.txt"
DOCKERFILE = BACKEND_ROOT / "Dockerfile"

DEV_ONLY_PACKAGES = (
    "pytest",
    "pytest-asyncio",
    "black",
    "flake8",
    "mypy",
    "mypy_extensions",
    "isort",
    "pre-commit",
    "pyflakes",
    "pycodestyle",
    "mccabe",
    "pytokens",
    "iniconfig",
    "pluggy",
    "pathspec",
)

RUNTIME_REQUIRED = (
    "fastapi",
    "uvicorn",
    "gunicorn",
    "sqlalchemy",
    "asyncpg",
    "alembic",
    "redis",
    "cryptography",
    "PyJWT",
    "pyclamd",  # I-A6: ClamAV scanner debe viajar en la imagen prod
    "httpx",    # S-A6: httpx async client debe estar en runtime
    "slowapi",
    "starlette",
    "pydantic",
)


def _read_lines(path: Path) -> list[str]:
    assert path.exists(), f"Missing file: {path}"
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _package_names(lines: list[str]) -> set[str]:
    names: set[str] = set()
    for line in lines:
        # ``pkg==1.2.3`` → ``pkg``
        name = line.split("==")[0].split(">=")[0].split("<=")[0].strip().lower()
        names.add(name)
    return names


def test_prod_requirements_excludes_dev_tooling():
    prod_packages = _package_names(_read_lines(PROD_REQS))
    forbidden = [pkg.lower() for pkg in DEV_ONLY_PACKAGES if pkg.lower() in prod_packages]
    assert not forbidden, (
        f"requirements-prod.txt embarca paquetes de dev: {forbidden}. "
        "Mover a requirements.txt o requirements-dev.txt."
    )


def test_prod_requirements_includes_runtime_packages():
    prod_packages = _package_names(_read_lines(PROD_REQS))
    missing = [pkg for pkg in RUNTIME_REQUIRED if pkg.lower() not in prod_packages]
    assert not missing, (
        f"requirements-prod.txt no incluye paquetes runtime esenciales: {missing}"
    )


def test_dockerfile_installs_prod_requirements():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "requirements-prod.txt" in text, (
        "El Dockerfile debe COPY+pip install requirements-prod.txt (no requirements.txt)"
    )
    # Y NO debe instalar el archivo general en el builder stage
    assert "pip install --no-cache-dir -r requirements.txt" not in text, (
        "El Dockerfile sigue instalando requirements.txt — debe usar SÓLO "
        "requirements-prod.txt en producción"
    )
