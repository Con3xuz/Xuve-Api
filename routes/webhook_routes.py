"""
Webhook endpoint for inbound payment confirmations.

Security:
  - HMAC-SHA256 signature validation via X-PagoMovil-Signature header.
  - Falls back to IP allowlist if PAGO_MOVIL_WEBHOOK_SECRET is not set.
  - Never exposes internal DB state in error responses (always HTTP 200).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.notificator_service import NotificatorService
from application.services.payment_webhook_service import PaymentWebhookService
from infrastructure.database import get_async_session
from fastapi import Depends

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["Webhooks"])

_WEBHOOK_SECRET = os.environ.get("PAGO_MOVIL_WEBHOOK_SECRET", "")
_ALLOWED_IPS = set(
    filter(None, os.environ.get("PAGO_MOVIL_ALLOWED_IPS", "").split(","))
)


class PagoMovilPayload(BaseModel):
    reference: str
    phone: str
    amount_bs: str
    bank_code: str | None = None
    timestamp: str | None = None


def _is_production() -> bool:
    return os.environ.get("ENVIRONMENT", "development").lower() == "production"


async def _verify_request(request: Request, raw_body: bytes) -> None:
    """Validate the webhook sender via HMAC or IP allowlist.

    Fail-closed contract:
      - In production, if neither HMAC secret nor IP allowlist is configured,
        the webhook returns 503 instead of accepting the payload.
      - HMAC signature, when configured, is mandatory and must match.
      - IP allowlist, when configured, is enforced.
    """
    if not _WEBHOOK_SECRET and not _ALLOWED_IPS:
        if _is_production():
            logger.error("webhook.pago_movil.security_not_configured_in_production")
            raise HTTPException(status_code=503, detail="service_unavailable")
        logger.warning("webhook.pago_movil.dev_mode_no_security")
        return

    if _WEBHOOK_SECRET:
        signature = request.headers.get("X-PagoMovil-Signature", "")
        expected = hmac.new(
            _WEBHOOK_SECRET.encode(), raw_body, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            logger.warning(
                "webhook.pago_movil.invalid_signature ip=%s",
                request.client.host if request.client else "?",
            )
            raise HTTPException(status_code=403, detail="invalid_signature")
        return

    if _ALLOWED_IPS:
        client_ip = request.client.host if request.client else ""
        if client_ip not in _ALLOWED_IPS:
            logger.warning("webhook.pago_movil.ip_not_allowed ip=%s", client_ip)
            raise HTTPException(status_code=403, detail="ip_not_allowed")
        return


@router.post("/payment/pago-movil")
async def pago_movil_webhook(
    request: Request,
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """
    Called by the Pago Móvil bank / aggregator when a transfer is confirmed.
    Always returns HTTP 200 — the provider must not learn about our internal state.
    """
    raw_body = await request.body()
    await _verify_request(request, raw_body)

    try:
        payload = PagoMovilPayload.model_validate_json(raw_body)
    except Exception:
        # Malformed body — return 200 so the provider does not retry indefinitely
        logger.warning("webhook.pago_movil.malformed_body")
        return {"matched": False, "error": "malformed_body"}

    notificator = NotificatorService(session=session)
    svc = PaymentWebhookService(session=session, notificator=notificator)

    try:
        result = await svc.process_pago_movil(
            reference=payload.reference,
            phone=payload.phone,
            amount_bs=payload.amount_bs,
            bank_code=payload.bank_code,
        )
    except Exception as exc:
        logger.error("webhook.pago_movil.processing_error error=%s", exc)
        return {"matched": False, "error": "processing_error"}

    return result
