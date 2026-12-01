from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.audit_log import AuditLog
from utils.observability import get_logger
from utils.pii_mask import redact_audit_details

_logger = get_logger(__name__)


class AuditLogRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_log(
        self,
        *,
        actor_id: uuid.UUID,
        action: str,
        target_entity: str,
        target_id: uuid.UUID,
        details: dict[str, Any] | None = None,
        ip_address: str | None = None,
        result: str = "success",
    ) -> AuditLog:
        # S4-A4: redacta teléfonos, cédulas y referencias bancarias antes
        # de persistir en JSONB. Los logs son inmutables vía trigger en
        # PostgreSQL, por lo que la PII en claro nunca debe entrar.
        safe_details = redact_audit_details(details or {})
        if not isinstance(safe_details, dict):
            safe_details = {}
        log = AuditLog(
            actor_id=actor_id,
            action=action,
            target_entity=target_entity,
            target_id=target_id,
            details=safe_details,
            ip_address=ip_address,
            result=result,
        )
        self.session.add(log)
        await self.session.flush()
        await self.session.refresh(log)
        return log

    async def log_tamper_attempt(
        self,
        *,
        attempted_action: str,
        actor_info: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Log a CRITICAL security event when an attempt to modify audit_logs is detected.

        This fires both at the application layer (before reaching the DB trigger)
        and catches the PostgreSQL InternalError raised by trg_audit_logs_immutable
        if a raw SQL DELETE/UPDATE somehow bypasses application guards.

        Should be called by any code path that attempts to delete or modify audit log rows.
        """
        _logger.critical(
            "security.audit_log.tamper_attempt",
            extra={
                "extra_fields": {
                    "event": "security.audit_log.tamper_attempt",
                    "attempted_action": attempted_action,
                    "actor_info": actor_info,
                    "details": details or {},
                }
            },
        )

    async def attempt_delete_audit_log(
        self,
        *,
        log_id: uuid.UUID,
        actor_info: str,
    ) -> None:
        """Attempt to delete an audit log record.

        Always fails: the PostgreSQL trigger trg_audit_logs_immutable fires and
        raises an exception.  This method logs CRITICAL at both the application
        layer (before the DB call) and catches the DB-level exception so that
        the security event is recorded regardless of where the code path leads.
        """
        await self.log_tamper_attempt(
            attempted_action="DELETE",
            actor_info=actor_info,
            details={"log_id": str(log_id)},
        )
        try:
            await self.session.execute(
                text("DELETE FROM audit_logs WHERE id = :id"),
                {"id": str(log_id)},
            )
        except DBAPIError as exc:
            _logger.critical(
                "security.audit_log.immutability_trigger_fired",
                extra={
                    "extra_fields": {
                        "event": "security.audit_log.immutability_trigger_fired",
                        "actor_info": actor_info,
                        "log_id": str(log_id),
                        "db_error": str(exc.orig) if exc.orig else str(exc),
                    }
                },
            )
            raise
