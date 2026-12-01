from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import uuid
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

_request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)
OBS_SERVICE_NAME = os.environ.get("OBS_SERVICE_NAME", "omni-superapp-backend")
OBS_ENVIRONMENT = os.environ.get("ENVIRONMENT", "development")
REDACTED_VALUE = "[REDACTED]"
_SENSITIVE_FIELD_EXACT = {
    "password",
    "token",
    "secret",
    "authorization",
    "cookie",
    "session_token",
    "email",
    "phone",
    "document",
    "document_id",
    "cedula",
    "address",
    "latitude",
    "longitude",
    # client_ip and ip_address intentionally NOT redacted:
    # IPs are required for security incident investigation and have a legitimate
    # legal basis under audit/fraud-prevention purposes.
    "location",
    "coordinate",
    "coordinates",
}
_SENSITIVE_FIELD_SUFFIXES = (
    "_password",
    "_token",
    "_secret",
    "_session",
    "_email",
    "_phone",
    "_document",
    "_document_id",
    "_cedula",
    "_address",
    "_lat",
    "_lng",
    "_lon",
    "_latitude",
    "_longitude",
    "_location",
    "_coordinates",
    "_ip",
    "_ip_address",
)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def get_request_id() -> str | None:
    return _request_id_ctx.get()


def set_request_id(request_id: str) -> Token[str | None]:
    return _request_id_ctx.set(request_id)


def clear_request_id(token: Token[str | None]) -> None:
    _request_id_ctx.reset(token)


def _normalize_field(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_normalize_field(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _normalize_field(item) for key, item in value.items()}
    return str(value)


def _is_sensitive_field(field_name: str) -> bool:
    normalized = field_name.lower()
    if normalized in _SENSITIVE_FIELD_EXACT:
        return True
    if normalized.endswith(_SENSITIVE_FIELD_SUFFIXES):
        return True
    if "authorization" in normalized or "cookie" in normalized:
        return True
    return False


def _sanitize_field(field_name: str, value: Any) -> Any:
    if _is_sensitive_field(field_name):
        return REDACTED_VALUE
    if isinstance(value, dict):
        return {
            str(key): _sanitize_field(str(key), item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_field(field_name, item) for item in value]
    return _normalize_field(value)


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service": OBS_SERVICE_NAME,
            "environment": OBS_ENVIRONMENT,
        }
        request_id = get_request_id()
        if request_id:
            payload["request_id"] = request_id

        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(
                {
                    str(field_name): _sanitize_field(str(field_name), field_value)
                    for field_name, field_value in extra_fields.items()
                }
            )

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False)


def configure_structured_logging() -> None:
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root_logger = logging.getLogger()

    if getattr(root_logger, "_omni_structured_configured", False):
        root_logger.setLevel(level)
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(level)
    handler.setFormatter(JsonLogFormatter())

    root_logger.handlers = [handler]
    root_logger.setLevel(level)
    setattr(root_logger, "_omni_structured_configured", True)


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    logger.log(
        level,
        event,
        extra={
            "extra_fields": {
                "event": event,
                **{key: _normalize_field(value) for key, value in fields.items()},
            }
        },
    )


class RequestContextMiddleware(BaseHTTPMiddleware):
    def __init__(self, app):
        super().__init__(app)
        self.logger = get_logger("http.request")

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming_request_id = request.headers.get("X-Request-ID", "")
        # Accept only safe alphanum/dash/underscore IDs (max 64 chars) to prevent log injection.
        if incoming_request_id and re.match(r'^[a-zA-Z0-9\-_]{1,64}$', incoming_request_id):
            request_id = incoming_request_id
        else:
            request_id = uuid.uuid4().hex
        token = set_request_id(request_id)
        request.state.request_id = request_id

        method = request.method
        path = request.url.path
        client_ip = request.client.host if request.client else None
        started_at = time.perf_counter()

        log_event(
            self.logger,
            "http.request.started",
            method=method,
            path=path,
            client_ip=client_ip,
        )

        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - started_at) * 1000, 2)
            self.logger.exception(
                "http.request.failed",
                extra={
                    "extra_fields": {
                        "event": "http.request.failed",
                        "method": method,
                        "path": path,
                        "client_ip": client_ip,
                        "duration_ms": duration_ms,
                    }
                },
            )
            clear_request_id(token)
            raise

        duration_ms = round((time.perf_counter() - started_at) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        log_event(
            self.logger,
            "http.request.completed",
            method=method,
            path=path,
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        clear_request_id(token)
        return response
