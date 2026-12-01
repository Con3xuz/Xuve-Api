"""Retention de sesiones revocadas/expiradas (PII-A6).

Uso::

    python -m scripts.purge_old_sessions [--days 30]

Borra filas de ``sessions`` que estén revocadas o cuyo ``expires_at`` haya
pasado hace más de N días (default 30). Mantiene la auditoría de uso reciente
y limita el horizonte de correlación de IPs hasheadas.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import delete  # noqa: E402

from infrastructure.database import AsyncSessionLocal  # noqa: E402
from infrastructure.models.identity import Session  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("purge_sessions")


async def run(days: int) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(days, 1))
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            delete(Session)
            .where(
                (
                    (Session.revoked_at.is_not(None)) & (Session.revoked_at < cutoff)
                )
                | (Session.expires_at < cutoff)
            )
        )
        await session.commit()
        deleted = result.rowcount or 0
    log.info("purge_sessions.done deleted=%s cutoff=%s", deleted, cutoff.isoformat())
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.days)))
