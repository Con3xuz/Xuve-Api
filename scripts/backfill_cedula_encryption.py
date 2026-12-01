"""Backfill cifrado de cédulas existentes (PII-A2).

Uso:
    python -m scripts.backfill_cedula_encryption

Pre-requisitos:
    * Variable de entorno OMNI_ENCRYPTION_KEY definida (igual que en runtime).
    * Migración a1b2c3d4e5f6 NO aplicada todavía (la columna legacy ``cedula``
      aún existe). El script lee el plaintext, lo cifra y escribe en
      ``cedula_encrypted`` + ``cedula_last4``.

Después de correr el script con éxito, aplique la migración para descartar
la columna legacy en texto plano.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import text  # noqa: E402

from infrastructure.database import AsyncSessionLocal  # noqa: E402
from utils.crypto import encrypt_field  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_cedula")


async def run() -> int:
    if not os.environ.get("OMNI_ENCRYPTION_KEY"):
        log.error("OMNI_ENCRYPTION_KEY no está definida — abortando")
        return 2

    migrated = 0
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text(
                "SELECT id, cedula FROM users "
                "WHERE cedula IS NOT NULL AND cedula <> '' "
                "AND cedula_encrypted IS NULL"
            )
        )
        rows = result.fetchall()
        for row in rows:
            user_id, plaintext = row[0], (row[1] or "").strip()
            if not plaintext:
                continue
            encrypted = encrypt_field(plaintext)
            digits = "".join(ch for ch in plaintext if ch.isdigit())
            last4 = digits[-4:] if digits else None
            await session.execute(
                text(
                    "UPDATE users SET cedula_encrypted = :enc, cedula_last4 = :l4 "
                    "WHERE id = :uid"
                ),
                {"enc": encrypted, "l4": last4, "uid": user_id},
            )
            migrated += 1
        await session.commit()
    log.info("backfill_cedula.done migrated=%s", migrated)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
