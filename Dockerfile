# ── Stage 1: builder ─────────────────────────────────────────────────────────
# Instala todas las dependencias Python (incluye gcc/libpq-dev para compilar
# extensiones C como asyncpg). El compilador NO viajará a la imagen final.
FROM python:3.11.13-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Crear virtualenv aislado para copiar limpiamente al runtime stage
RUN python -m venv /venv
ENV PATH="/venv/bin:$PATH"

# I-A5: la imagen de producción instala SOLO requirements-prod.txt para
# evitar embarcar pytest/black/mypy/pre-commit y reducir superficie de
# ataque. ``requirements.txt`` (con dev deps) sigue disponible en el repo
# para CI y entornos de desarrollo, pero no entra al runtime container.
COPY requirements-prod.txt .
RUN pip install --no-cache-dir -r requirements-prod.txt


# ── Stage 2: runtime ─────────────────────────────────────────────────────────
# Imagen final: sólo el intérprete Python, libpq5 (runtime de asyncpg/psycopg),
# el virtualenv compilado y el código fuente. Sin gcc, sin libpq-dev, sin tests.
FROM python:3.11.13-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PATH="/venv/bin:$PATH"
ENV PIP_DISABLE_PIP_VERSION_CHECK=1

# libpq5: biblioteca en tiempo de ejecución requerida por asyncpg/psycopg2
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Usuario de sistema no privilegiado — sin shell, sin home, sin password
RUN groupadd --system omni_user \
    && useradd --system --gid omni_user --no-create-home --shell /usr/sbin/nologin omni_user

WORKDIR /app

# Paquetes Python compilados desde el builder (sin las herramientas de build)
COPY --from=builder /venv /venv

# Código fuente (propiedad de root → read-only para omni_user)
COPY --chown=root:root . .

# Sprint 5 — rootfs inmutable. Solo /app/uploads (volumen nombrado en
# docker-compose) y los tmpfs declarados allí (/tmp, /run, /var/tmp) son
# escribibles en runtime. El resto de /app es propiedad de root y queda
# read-only por la flag ``read_only: true`` del contenedor.
#
# /app/uploads se sigue creando aquí con los permisos correctos: si el
# operador no monta el volumen (entornos de prueba) la app arranca igual
# y escribe en el FS local del contenedor (que en prod estará read-only,
# así que sin volumen los uploads fallan — fail-closed por diseño).
RUN mkdir -p /app/uploads /app/uploads/quarantine \
    && chown omni_user:omni_user /app/uploads /app/uploads/quarantine \
    && chmod 750 /app/uploads /app/uploads/quarantine \
    && chmod 555 entrypoint.sh

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

# Cambio de usuario ANTES del ENTRYPOINT: Gunicorn y Alembic corren sin root
USER omni_user

ENTRYPOINT ["bash", "entrypoint.sh"]
