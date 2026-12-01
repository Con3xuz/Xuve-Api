#!/bin/bash
# OMNI SuperApp — Production entrypoint
# Runs Alembic migrations (idempotente) before starting Gunicorn.
# If migrations fail, the container exits immediately (set -e) and
# docker-compose / Kubernetes will surface the error in logs.
set -e

echo "[entrypoint] Running Alembic migrations..."
alembic upgrade head
echo "[entrypoint] Migrations complete. Starting server..."

exec gunicorn server:app \
    --workers 4 \
    --worker-class uvicorn.workers.UvicornWorker \
    --bind 0.0.0.0:8000 \
    --timeout 120 \
    --access-logfile - \
    --error-logfile -
