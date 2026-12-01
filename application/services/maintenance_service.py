"""Periodic maintenance tasks: quarantine cleanup and audit-log archiving.

Scheduled via the FastAPI lifespan background task in server.py.
Each task is idempotent — safe to run multiple times without side-effects.
"""
from __future__ import annotations

import logging
import os
import stat as stat_module
import time
from typing import Any

import anyio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from utils.observability import get_logger, log_event

logger = get_logger(__name__)

QUARANTINE_RETENTION_HOURS: int = int(os.getenv("QUARANTINE_RETENTION_HOURS", "24"))
AUDIT_LOG_ARCHIVE_DAYS: int = int(os.getenv("AUDIT_LOG_ARCHIVE_DAYS", "90"))


async def cleanup_quarantine_files(
    quarantine_dir: str,
    *,
    older_than_hours: int = QUARANTINE_RETENTION_HOURS,
) -> int:
    """Delete regular files from quarantine_dir that are older than older_than_hours.

    These are files that were written to quarantine during an upload but never
    promoted to the public directory because they failed integrity/AV checks.
    Returns the count of files deleted.
    """
    cutoff = time.time() - (older_than_hours * 3600)

    def _scan_and_delete() -> tuple[int, list[str]]:
        deleted = 0
        names: list[str] = []
        try:
            entries = os.listdir(quarantine_dir)
        except FileNotFoundError:
            return 0, []
        for filename in entries:
            filepath = os.path.join(quarantine_dir, filename)
            try:
                st = os.stat(filepath)
                if stat_module.S_ISREG(st.st_mode) and st.st_mtime < cutoff:
                    os.unlink(filepath)
                    deleted += 1
                    names.append(filename)
            except (FileNotFoundError, OSError):
                pass
        return deleted, names

    deleted, filenames = await anyio.to_thread.run_sync(_scan_and_delete)

    if deleted:
        log_event(
            logger,
            "maintenance.quarantine.cleanup_complete",
            level=logging.INFO,
            files_deleted=deleted,
            quarantine_dir=quarantine_dir,
            older_than_hours=older_than_hours,
        )

    return deleted


async def archive_old_audit_logs(
    session: AsyncSession,
    *,
    older_than_days: int = AUDIT_LOG_ARCHIVE_DAYS,
) -> int:
    """Copy audit_logs older than older_than_days into audit_logs_archive.

    Uses INSERT … ON CONFLICT (id) DO NOTHING so the operation is idempotent.
    Original records are NOT deleted — the immutability trigger on audit_logs
    prevents any DELETE.  The archive table exists for cold-storage export and
    fast queries over historical data without hitting the hot table.

    Returns the number of rows newly inserted into the archive.
    """
    result = await session.execute(
        text(
            """
            INSERT INTO audit_logs_archive
                (id, actor_id, action, target_entity, target_id, details,
                 ip_address, result, created_at, archived_at)
            SELECT
                id, actor_id, action, target_entity, target_id, details,
                ip_address, result, created_at, NOW()
            FROM audit_logs
            WHERE created_at < NOW() - (INTERVAL '1 day' * :days)
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {"days": older_than_days},
    )
    archived_count: int = result.rowcount or 0
    await session.commit()

    if archived_count:
        log_event(
            logger,
            "maintenance.audit_logs.archive_complete",
            level=logging.INFO,
            rows_archived=archived_count,
            older_than_days=older_than_days,
        )

    return archived_count
