from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.auth_service import (
    AuthService,
    MFANotConfiguredError,
    UserNotFoundError,
)
from application.services.config_service import ConfigService
from application.services.wallet_service import (
    FinancialOperationNotFoundError,
    HoldNotFoundError,
    HoldStateError,
    IdempotencyConflictError,
    InsufficientFundsError,
    InvalidAmountError,
    InvalidOperationStateError,
    WalletNotFoundError,
    WalletService,
    WalletServiceError,
)
from infrastructure.database import get_async_session
from infrastructure.models.wallet import (
    Subscription,
    SubscriptionHistory,
    WalletLedger,
    WalletWithdrawalRequest,
)
from infrastructure.repositories.user_repository import UserRepository
from infrastructure.repositories.wallet_repository import WalletRepository
from models.wallet_models import WalletHold, WalletRecharge, WalletWithdraw
from utils.auth import get_current_user, require_admin_mfa
from utils.rate_limiter import get_user_and_ip_rate_limit_key, limiter

# W-A6 / S4-A3: retiros que disparen cualquiera de las condiciones siguientes
# exigen un OTP TOTP válido en X-MFA-Token, aunque el usuario ya esté
# autenticado. Token JWT robado no basta.
#   1) Monto puntual >= $100
#   2) Suma acumulada del día (incluido este retiro) >= $100
#   3) Cambio de datos de Pago Móvil (banco/teléfono/cédula) en los últimos 7 días
#   4) (TODO antifraude) Primer retiro registrado desde este dispositivo/IP
WITHDRAW_STEP_UP_USD_THRESHOLD = Decimal("100.00")
WITHDRAW_STEP_UP_DAILY_THRESHOLD_USD = Decimal("100.00")
WITHDRAW_PAYOUT_CHANGE_WINDOW_DAYS = 7

# Estados que cuentan como "retiro real" para la suma diaria — excluye los
# rechazados / cancelados para que un atacante no pueda inflar el contador.
_LIVE_WITHDRAW_STATUSES = ("pending_approval", "approved", "processing", "paid")


async def _sum_user_withdrawals_today_usd(
    *,
    session: AsyncSession,
    user_id: str,
) -> Decimal:
    """Suma de retiros 'vivos' del usuario desde 00:00 UTC del día actual."""
    today_start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    stmt = select(func.coalesce(func.sum(WalletWithdrawalRequest.amount_usd), 0)).where(
        WalletWithdrawalRequest.user_id == user_id,
        WalletWithdrawalRequest.status.in_(_LIVE_WITHDRAW_STATUSES),
        WalletWithdrawalRequest.created_at >= today_start,
    )
    result = await session.execute(stmt)
    total = result.scalar_one() or 0
    return Decimal(str(total))


async def _payout_data_changed_recently(
    *,
    session: AsyncSession,
    user_id: str,
    bank_name: str,
    phone: str,
    document_id: str,
) -> bool:
    """¿El último retiro 'vivo' usó datos distintos a los actuales y es reciente?

    Si el usuario nunca retiró antes -> ``False`` (no hay 'cambio'; aplican las
    otras reglas). Si el último retiro tiene los mismos datos -> ``False``.
    Si difiere y se creó dentro de ``WITHDRAW_PAYOUT_CHANGE_WINDOW_DAYS`` ->
    ``True`` (forzar MFA).
    """
    stmt = (
        select(WalletWithdrawalRequest)
        .where(
            WalletWithdrawalRequest.user_id == user_id,
            WalletWithdrawalRequest.status.in_(_LIVE_WITHDRAW_STATUSES),
        )
        .order_by(WalletWithdrawalRequest.created_at.desc())
        .limit(1)
    )
    result = await session.execute(stmt)
    last = result.scalar_one_or_none()
    if last is None:
        return False
    same_data = (
        (last.bank_name or "").strip().lower() == (bank_name or "").strip().lower()
        and (last.phone or "").strip() == (phone or "").strip()
        and (last.document_id or "").strip().lower() == (document_id or "").strip().lower()
    )
    if same_data:
        return False
    cutoff = datetime.now(timezone.utc) - timedelta(
        days=WITHDRAW_PAYOUT_CHANGE_WINDOW_DAYS
    )
    last_created = last.created_at
    if last_created.tzinfo is None:
        last_created = last_created.replace(tzinfo=timezone.utc)
    return last_created >= cutoff


async def _enforce_step_up_mfa_for_amount(
    *,
    request: Request,
    session: AsyncSession,
    user: dict,
    amount_usd: Decimal,
    bank_name: str | None = None,
    phone: str | None = None,
    document_id: str | None = None,
) -> None:
    """Step-Up MFA dinámico para retiros (S4-A3).

    Dispara MFA si CUALQUIERA de las condiciones se cumple:
      * ``amount_usd`` >= ``WITHDRAW_STEP_UP_USD_THRESHOLD`` (umbral puntual).
      * ``amount_usd`` + retiros 'vivos' previos del día (UTC) >= umbral diario
        (defensa contra ``smurfing``: 11 retiros de $9.99 quedaban antes por
        debajo del gate puntual).
      * Datos de Pago Móvil distintos a los del último retiro y dentro de la
        ventana de cambio reciente (``WITHDRAW_PAYOUT_CHANGE_WINDOW_DAYS``):
        el atacante que tomó la cuenta y cambió banco/teléfono/cédula no puede
        cobrar al primer intento sin presentar el OTP.

    TODO antifraude (S4-A3 - dispositivo/IP):
        Cuando se incorpore el tracking de ``device_fingerprint`` y/o ``actor_ip``
        sobre ``wallet_withdrawal_requests`` (o tabla auxiliar de sesiones),
        ampliar este guard para exigir MFA también en el primer retiro
        registrado desde un dispositivo/IP nunca visto. Mientras tanto, el
        umbral diario y el detector de cambio de datos cubren el caso típico
        de ATO + nueva cuenta destino.
    """
    today_total = await _sum_user_withdrawals_today_usd(
        session=session, user_id=str(user["user_id"])
    )
    cumulative_with_current = today_total + amount_usd

    payout_changed = False
    if bank_name and phone and document_id:
        payout_changed = await _payout_data_changed_recently(
            session=session,
            user_id=str(user["user_id"]),
            bank_name=bank_name,
            phone=phone,
            document_id=document_id,
        )

    needs_mfa = (
        amount_usd >= WITHDRAW_STEP_UP_USD_THRESHOLD
        or cumulative_with_current >= WITHDRAW_STEP_UP_DAILY_THRESHOLD_USD
        or payout_changed
    )
    if not needs_mfa:
        return

    otp = request.headers.get("X-MFA-Token", "").strip()
    if not otp:
        if payout_changed:
            reason = (
                "MFA requerido: detectamos un cambio reciente de datos de Pago Móvil. "
                "Incluya X-MFA-Token."
            )
        elif amount_usd >= WITHDRAW_STEP_UP_USD_THRESHOLD:
            reason = (
                "MFA requerido para retiros >= "
                f"${WITHDRAW_STEP_UP_USD_THRESHOLD}. Incluya X-MFA-Token."
            )
        else:
            reason = (
                "MFA requerido: el acumulado de retiros del día alcanza "
                f"${WITHDRAW_STEP_UP_DAILY_THRESHOLD_USD}. Incluya X-MFA-Token."
            )
        raise HTTPException(status_code=428, detail=reason)

    auth_service = AuthService(session=session, user_repository=UserRepository(session))
    try:
        valid = await auth_service.verify_admin_mfa(
            user_id=str(user["user_id"]),
            otp=otp,
        )
    except MFANotConfiguredError as exc:
        raise HTTPException(
            status_code=428,
            detail="MFA no configurado. Configure su autenticador en POST /api/auth/mfa/setup",
        ) from exc
    except UserNotFoundError as exc:
        raise HTTPException(status_code=401, detail="Not authenticated") from exc
    if not valid:
        raise HTTPException(status_code=403, detail="Código MFA inválido o expirado")

router = APIRouter(prefix="/wallet", tags=["Wallet"])

exchange_router = APIRouter(tags=["Exchange Rate"])

def get_config_service(
    session: AsyncSession = Depends(get_async_session),
) -> ConfigService:
    return ConfigService(session=session)


def get_wallet_service(
    session: AsyncSession = Depends(get_async_session),
) -> WalletService:
    return WalletService(session=session, wallet_repository=WalletRepository(session))

def _require_idempotency_key(idempotency_key: str | None) -> str:
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Header Idempotency-Key es obligatorio")
    normalized = idempotency_key.strip()
    if not normalized:
        raise HTTPException(status_code=400, detail="Header Idempotency-Key es obligatorio")
    return normalized


@router.get("/balance")
async def get_wallet_balance(
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    balance_data = await wallet_service.get_balance(user_id=user["user_id"])
    return {
        "balance": balance_data["balance"],
        "currency": "USD",
    }


@limiter.limit("3/hour", key_func=get_user_and_ip_rate_limit_key)
@router.post("/recharge")
async def recharge_wallet(
    request: Request,
    recharge: WalletRecharge,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
    config_service: ConfigService = Depends(get_config_service),
):
    try:
        if recharge.amount_bs <= 0:
            raise InvalidAmountError("Monto de recarga inválido")

        exchange_rate = await config_service.get_exchange_rate()
        amount_usd = recharge.amount_bs / exchange_rate
        normalized_idempotency_key = _require_idempotency_key(idempotency_key)
        result = await wallet_service.request_recharge(
            user_id=user["user_id"],
            amount_bs=recharge.amount_bs,
            exchange_rate=exchange_rate,
            payment_method=recharge.payment_method,
            payment_reference=recharge.reference,
            bank_name=recharge.bank_name,
            phone=recharge.phone,
            idempotency_key=normalized_idempotency_key,
            actor_ip=request.client.host if request.client else None,
        )
        return {
            "message": "Recarga registrada, pendiente de verificación",
            "status": result["recharge"]["status"],
            "recharge_id": result["recharge"]["recharge_id"],
            "amount_usd": amount_usd,
            "credited": result["credited"],
            "idempotent_replay": result["idempotent_replay"],
        }
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidAmountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

@limiter.limit("10/minute", key_func=get_user_and_ip_rate_limit_key)
@router.get("/recharges")
async def list_recharge_requests(
    request: Request,
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    return await wallet_service.list_recharge_requests(user_id=user["user_id"], limit=100)


@router.post("/recharge/{recharge_id}/approve")
async def approve_recharge(
    recharge_id: str,
    provider_reference: str | None = None,
    user: dict = Depends(require_admin_mfa),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    try:
        result = await wallet_service.approve_recharge(
            recharge_request_id=recharge_id,
            actor_user_id=user["user_id"],
            provider_reference=provider_reference,
        )
        return {
            "message": "Recarga aprobada y acreditada",
            "status": result["recharge"]["status"],
            "recharge": result["recharge"],
            "ledger_entry": result.get("ledger_entry"),
            "wallet": result.get("wallet"),
            "idempotent_replay": result["idempotent_replay"],
        }
    except FinancialOperationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        # W-A10: comprobante bancario reutilizado.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidOperationStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/recharge/{recharge_id}/reject")
async def reject_recharge(
    recharge_id: str,
    reason: str | None = None,
    user: dict = Depends(require_admin_mfa),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    try:
        result = await wallet_service.reject_recharge(
            recharge_request_id=recharge_id,
            actor_user_id=user["user_id"],
            reason=reason,
        )
        return {
            "message": "Recarga rechazada",
            "status": result["recharge"]["status"],
            "recharge": result["recharge"],
            "idempotent_replay": result["idempotent_replay"],
        }
    except FinancialOperationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidOperationStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@limiter.limit("3/hour", key_func=get_user_and_ip_rate_limit_key)
@router.post("/withdraw")
async def withdraw_wallet(
    request: Request,
    withdraw: WalletWithdraw,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
    session: AsyncSession = Depends(get_async_session),
):
    try:
        normalized_idempotency_key = _require_idempotency_key(idempotency_key)
        try:
            amount_decimal = Decimal(str(withdraw.amount_usd))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Monto inválido") from exc
        await _enforce_step_up_mfa_for_amount(
            request=request,
            session=session,
            user=user,
            amount_usd=amount_decimal,
            bank_name=withdraw.bank_name,
            phone=withdraw.phone,
            document_id=withdraw.cedula,
        )
        result = await wallet_service.request_withdrawal(
            user_id=user["user_id"],
            amount_usd=withdraw.amount_usd,
            bank_name=withdraw.bank_name,
            phone=withdraw.phone,
            document_id=withdraw.cedula,
            description=f"Retiro a Pago Móvil - {withdraw.bank_name}",
            idempotency_key=normalized_idempotency_key,
            actor_ip=request.client.host if request.client else None,
        )
        return {
            "message": "Solicitud de retiro registrada",
            "status": result["withdrawal"]["status"],
            "withdrawal_id": result["withdrawal"]["withdrawal_id"],
            "transaction_id": result["withdrawal"]["withdrawal_id"],
            "idempotent_replay": result["idempotent_replay"],
        }
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (InvalidAmountError, InsufficientFundsError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

@limiter.limit("10/minute", key_func=get_user_and_ip_rate_limit_key)
@router.get("/withdrawals")
async def list_withdrawal_requests(
    request: Request,
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    return await wallet_service.list_withdrawal_requests(user_id=user["user_id"], limit=100)


@router.post("/withdraw/{withdrawal_id}/approve")
async def approve_withdrawal(
    withdrawal_id: str,
    user: dict = Depends(require_admin_mfa),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    try:
        result = await wallet_service.approve_withdrawal(
            withdrawal_request_id=withdrawal_id,
            actor_user_id=user["user_id"],
        )
        return {
            "message": "Retiro aprobado",
            "status": result["withdrawal"]["status"],
            "withdrawal": result["withdrawal"],
            "idempotent_replay": result["idempotent_replay"],
        }
    except FinancialOperationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidOperationStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/withdraw/{withdrawal_id}/processing")
async def mark_withdrawal_processing(
    withdrawal_id: str,
    external_reference: str | None = None,
    user: dict = Depends(require_admin_mfa),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    try:
        result = await wallet_service.mark_withdrawal_processing(
            withdrawal_request_id=withdrawal_id,
            actor_user_id=user["user_id"],
            external_reference=external_reference,
        )
        return {
            "message": "Retiro marcado en procesamiento",
            "status": result["withdrawal"]["status"],
            "withdrawal": result["withdrawal"],
            "idempotent_replay": result["idempotent_replay"],
        }
    except FinancialOperationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidOperationStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/withdraw/{withdrawal_id}/settle")
async def settle_withdrawal(
    withdrawal_id: str,
    external_reference: str | None = None,
    user: dict = Depends(require_admin_mfa),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    try:
        result = await wallet_service.settle_withdrawal(
            withdrawal_request_id=withdrawal_id,
            actor_user_id=user["user_id"],
            external_reference=external_reference,
        )
        return {
            "message": "Retiro conciliado y debitado",
            "status": result["withdrawal"]["status"],
            "withdrawal": result["withdrawal"],
            "ledger_entry": result.get("ledger_entry"),
            "wallet": result.get("wallet"),
            "idempotent_replay": result["idempotent_replay"],
        }
    except FinancialOperationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidOperationStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/withdraw/{withdrawal_id}/reject")
async def reject_withdrawal(
    withdrawal_id: str,
    reason: str | None = None,
    user: dict = Depends(require_admin_mfa),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    try:
        result = await wallet_service.reject_withdrawal(
            withdrawal_request_id=withdrawal_id,
            actor_user_id=user["user_id"],
            reason=reason,
        )
        return {
            "message": "Retiro rechazado",
            "status": result["withdrawal"]["status"],
            "withdrawal": result["withdrawal"],
            "hold_release": result.get("hold_release"),
            "idempotent_replay": result["idempotent_replay"],
        }
    except FinancialOperationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidOperationStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/transactions")
async def get_transactions(
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    return await wallet_service.list_transactions(user_id=user["user_id"], limit=100)


@router.post("/hold")
async def create_wallet_hold(
    hold_data: WalletHold,
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    """Congelar fondos para garantías (Rent a Car, etc.)"""
    try:
        result = await wallet_service.process_payment_hold(
            user_id=user["user_id"],
            amount_usd=hold_data.amount_usd,
            reason=hold_data.reason,
            reference_id=hold_data.reference_id,
        )
        return {"message": "Fondos congelados exitosamente", "hold": result["hold"]}
    except (InvalidAmountError, InsufficientFundsError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/hold/{hold_id}/release")
async def release_wallet_hold(
    hold_id: str,
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    """Liberar fondos congelados"""
    try:
        hold = await wallet_service.release_hold(
            user_id=user["user_id"],
            hold_id=hold_id,
        )
        return {"message": "Fondos liberados", "amount": hold["amount_usd"]}
    except HoldNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HoldStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/hold/{hold_id}/charge")
async def charge_wallet_hold(
    hold_id: str,
    amount: float | None = None,
    user: dict = Depends(require_admin_mfa),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    """Cobrar fondos del hold (para penalizaciones, etc.)"""

    try:
        result = await wallet_service.charge_hold(
            hold_id=hold_id,
            amount_usd=amount,
            actor_user_id=user["user_id"],
            is_admin_action=True,
        )
        return {"message": "Fondos cobrados", "charged": result["charged_amount"]}
    except HoldNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (InvalidAmountError, InsufficientFundsError, HoldStateError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except WalletServiceError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/holds")
async def get_wallet_holds(
    user: dict = Depends(get_current_user),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    """Obtener holds activos del usuario"""
    return await wallet_service.list_holds(
        user_id=user["user_id"],
        active_only=True,
        limit=100,
    )


@router.get("/subscription")
async def get_subscription_status(
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
):
    """Consulta el estado del pase operativo de 24h ($1 USD) para socios."""
    import uuid  # noqa: PLC0415

    user_uuid = uuid.UUID(str(user["user_id"]))
    now = datetime.now(timezone.utc)

    stmt_active = (
        select(Subscription)
        .where(
            Subscription.user_id == user_uuid,
            Subscription.status == "activa",
        )
        .order_by(Subscription.next_billing_at.desc())
        .limit(1)
    )
    res_active = await session.execute(stmt_active)
    active_sub = res_active.scalar_one_or_none()

    stmt_total = select(func.count()).select_from(Subscription).where(
        Subscription.user_id == user_uuid
    )
    total_subs = (await session.execute(stmt_total)).scalar_one() or 0

    is_valid = False
    remaining_hours = 0.0
    expires_iso = None
    plan_code = None

    if active_sub and active_sub.next_billing_at:
        exp_dt = active_sub.next_billing_at
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        if exp_dt > now:
            is_valid = True
            expires_iso = exp_dt.isoformat()
            plan_code = active_sub.plan_code
            remaining_hours = round((exp_dt - now).total_seconds() / 3600.0, 1)

    return {
        "is_active": is_valid,
        "plan_code": plan_code,
        "expires_at": expires_iso,
        "remaining_hours": remaining_hours,
        "price_usd": 1.0,
        "can_claim_trial": total_subs == 0,
    }


@router.post("/subscription/activate")
async def activate_subscription(
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
):
    """Activa o extiende por 24 horas el pase operativo de socio ($1.00 USD desde Wallet, o prueba gratis inicial)."""
    import uuid  # noqa: PLC0415

    user_uuid = uuid.UUID(str(user["user_id"]))
    now = datetime.now(timezone.utc)
    wallet_repo = WalletRepository(session)

    try:
        wallet = await wallet_repo.get_wallet_by_user_id(
            user_id=user_uuid,
            wallet_type="principal",
            for_update=True,
        )
        if not wallet:
            wallet = await wallet_repo.create_wallet(
                user_id=user_uuid,
                wallet_type="principal",
                currency_code="USD",
            )

        stmt_total = select(func.count()).select_from(Subscription).where(
            Subscription.user_id == user_uuid
        )
        total_subs = (await session.execute(stmt_total)).scalar_one() or 0

        stmt_active = (
            select(Subscription)
            .where(
                Subscription.user_id == user_uuid,
                Subscription.status == "activa",
            )
            .order_by(Subscription.next_billing_at.desc())
            .limit(1)
            .with_for_update()
        )
        active_sub = (await session.execute(stmt_active)).scalar_one_or_none()

        active_holds = await wallet_repo.get_active_holds_total(wallet_id=wallet.id)
        available_balance = Decimal(str(wallet.balance)) - Decimal(str(active_holds))
        daily_price = Decimal("1.00")

        if total_subs == 0 and available_balance < daily_price:
            # Conceder prueba de bienvenida de 7 días si aún no tiene saldo ni suscripción previa
            new_expires = now + timedelta(days=7)
            sub = Subscription(
                user_id=user_uuid,
                wallet_id=wallet.id,
                plan_code="welcome_trial_7d",
                status="activa",
                amount=Decimal("0.00"),
                billing_cycle="diaria",
                started_at=now,
                next_billing_at=new_expires,
            )
            session.add(sub)
            await session.flush()
            session.add(
                SubscriptionHistory(
                    subscription_id=sub.id,
                    event_type="welcome_trial_activated",
                    old_status=None,
                    new_status="activa",
                    notes="Prueba de bienvenida de 7 días activada",
                )
            )
            await session.commit()
            return {
                "message": "Prueba gratuita de 7 días activada exitosamente",
                "is_active": True,
                "plan_code": sub.plan_code,
                "charged_usd": 0.0,
                "expires_at": new_expires.isoformat(),
                "wallet_balance": float(wallet.balance),
            }

        if available_balance < daily_price:
            raise HTTPException(
                status_code=400,
                detail=f"Saldo disponible insuficiente (${available_balance:.2f} USD). Necesitas $1.00 USD para activar 24 horas.",
            )

        wallet.balance = Decimal(str(wallet.balance)) - daily_price
        base_time = now
        if active_sub and active_sub.next_billing_at:
            exp_dt = active_sub.next_billing_at
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if exp_dt > now:
                base_time = exp_dt

        new_expires = base_time + timedelta(hours=24)

        if active_sub:
            active_sub.next_billing_at = new_expires
            active_sub.plan_code = "daily_partner_pass"
            active_sub.amount = daily_price
            sub = active_sub
            event_type = "renewed_24h"
        else:
            sub = Subscription(
                user_id=user_uuid,
                wallet_id=wallet.id,
                plan_code="daily_partner_pass",
                status="activa",
                amount=daily_price,
                billing_cycle="diaria",
                started_at=now,
                next_billing_at=new_expires,
            )
            session.add(sub)
            await session.flush()
            event_type = "activated_24h"

        ledger = WalletLedger(
            wallet_id=wallet.id,
            entry_type="SUBSCRIPTION_CHARGE",
            amount=-daily_price,
            reference_id=str(sub.id),
            description="Pase operativo de socio (24 horas)",
        )
        session.add(ledger)
        session.add(
            SubscriptionHistory(
                subscription_id=sub.id,
                event_type=event_type,
                old_status="activa" if active_sub else None,
                new_status="activa",
                notes="Cobro de $1.00 USD desde billetera principal",
            )
        )
        await session.commit()
    except HTTPException:
        await session.rollback()
        raise
    except Exception as exc:
        await session.rollback()
        raise HTTPException(status_code=500, detail="Error al activar suscripción") from exc

    return {
        "message": "Pase operativo de 24 horas activado",
        "is_active": True,
        "plan_code": sub.plan_code,
        "charged_usd": 1.0,
        "expires_at": new_expires.isoformat(),
        "wallet_balance": float(wallet.balance),
    }


@exchange_router.get("/exchange-rate")
async def get_exchange_rate(
    config_service: ConfigService = Depends(get_config_service),
):
    rate = await config_service.get_exchange_rate()
    return {
        "usd_to_bs": rate,
        "source": "database_cached",
    }


@exchange_router.post("/exchange-rate")
async def set_exchange_rate(
    rate: float,
    user: dict = Depends(require_admin_mfa),
    config_service: ConfigService = Depends(get_config_service),
):
    if rate <= 0:
        raise HTTPException(status_code=400, detail="Rate must be positive")

    new_rate = await config_service.update_exchange_rate(rate)

    return {
        "usd_to_bs": new_rate,
        "message": "Tasa actualizada en toda la plataforma",
    }
