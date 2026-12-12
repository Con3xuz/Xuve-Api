import os
from collections.abc import Iterable
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request

# Symmetric encryption helpers for sensitive DB fields — implementation in utils.crypto
# to keep auth_service.py free of circular imports.
from utils.crypto import decrypt_field as decrypt_mfa_secret  # noqa: F401
from utils.crypto import encrypt_field as encrypt_mfa_secret  # noqa: F401

from application.services.auth_service import (
    AuthService,
    AuthenticationError,
    MFANotConfiguredError,
    UserNotFoundError,
)
from infrastructure.database import AsyncSessionLocal
from infrastructure.repositories.user_repository import UserRepository

_MUTATIVE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

# Roles that require a second factor (TOTP) for critical actions.
_MFA_REQUIRED_ROLES = frozenset({"admin", "admin_ops", "admin_kyc"})

# Roles that require an active paid subscription to operate.
# "cliente" is free; admin roles are exempt.
_SUBSCRIPTION_REQUIRED_ROLES = frozenset({
    "conductor",
    "repartidor",
    "comercio",
    "rent_owner",
    "carga_pesada",
    "chofer_linea",
    "medico",
})

_SUBSCRIPTION_EXPIRED_MSG = (
    "Suscripción de 24h vencida. Por favor, active su cuenta con 1$ para continuar operando"
)
# These paths handle their own token extraction and are never gated by get_current_user,
# but listed here for documentation clarity.
_CSRF_EXEMPT_PATHS = {
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/logout",
    "/api/auth/refresh",
}


def hash_password(password: str) -> str:
    return AuthService.hash_password(password)


def verify_password(password: str, hashed: str) -> bool:
    return AuthService.verify_password(password, hashed)


def create_token(user_id: str, role: str) -> str:
    return AuthService.create_token(user_id, role)


async def get_current_user(request: Request) -> dict:
    # Bearer header is the primary auth mechanism (mobile + web); cookie is a fallback.
    token = None
    cookie_only = False

    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", maxsplit=1)[1].strip()

    if not token:
        token = request.cookies.get("access_token") or request.cookies.get("session_token")
        cookie_only = bool(token)

    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    # CSRF protection: a browser automatically sends cookies to any origin that matches
    # the SameSite policy, but cannot forge an Authorization header from a third-party
    # context. If auth comes exclusively from the cookie, reject state-changing methods.
    if cookie_only and request.method in _MUTATIVE_METHODS:
        path = request.url.path
        if path not in _CSRF_EXEMPT_PATHS:
            raise HTTPException(
                status_code=403,
                detail="CSRF protection: mutative requests require Bearer token authentication",
            )

    async with AsyncSessionLocal() as session:
        service = AuthService(session=session, user_repository=UserRepository(session))
        try:
            return await service.authenticate_token(token)
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc


def get_role_from_user(user: dict) -> str:
    role = user.get("role")
    return role if isinstance(role, str) else ""


def has_any_role(user: dict, allowed_roles: Iterable[str]) -> bool:
    role = get_role_from_user(user)
    return role in set(allowed_roles)


def require_admin_access(user: dict) -> None:
    if not has_any_role(user, ("admin", "admin_ops")):
        raise HTTPException(status_code=403, detail="Solo administradores")


def require_kyc_admin_access(user: dict) -> None:
    if not has_any_role(user, ("admin_kyc", "admin_ops")):
        raise HTTPException(status_code=403, detail="Solo admin_kyc o admin_ops")


async def require_admin_mfa(
    request: Request,
    user: dict = Depends(get_current_user),
) -> dict:
    """FastAPI dependency: enforce admin role + TOTP second-factor for admin/admin_ops.

    Usage — add to any critical admin endpoint:
        @router.post("/critical-action")
        async def critical_action(user: dict = Depends(require_admin_mfa)):
            ...

    Raises:
        HTTP 403 — caller does not have admin or admin_ops role.
        HTTP 428 — MFA required (header missing or MFA not configured).
        HTTP 403 — OTP code invalid or expired.
    """
    # Role check MUST come first — reject non-admin callers before any MFA logic.
    role = get_role_from_user(user)
    if role not in {"admin", "admin_ops"}:
        raise HTTPException(status_code=403, detail="Solo administradores")

    otp = request.headers.get("X-MFA-Token", "").strip()
    if not otp:
        raise HTTPException(
            status_code=428,
            detail="MFA requerido: incluya el código OTP en el header X-MFA-Token",
        )

    user_id = user.get("user_id")
    async with AsyncSessionLocal() as session:
        service = AuthService(session=session, user_repository=UserRepository(session))
        try:
            valid = await service.verify_admin_mfa(user_id=str(user_id), otp=otp)
        except MFANotConfiguredError:
            raise HTTPException(
                status_code=428,
                detail="MFA no configurado. Configure su autenticador en POST /api/auth/mfa/setup",
            )
        except UserNotFoundError:
            raise HTTPException(status_code=401, detail="Not authenticated")

    if not valid:
        raise HTTPException(status_code=403, detail="Código MFA inválido o expirado")

    return user


async def require_kyc_admin_mfa(
    request: Request,
    user: dict = Depends(get_current_user),
) -> dict:
    """FastAPI dependency: enforce KYC admin role + TOTP for admin_kyc/admin_ops.

    Raises:
        HTTP 403 — caller does not have admin_kyc or admin_ops role.
        HTTP 428 — MFA required (header missing or MFA not configured).
        HTTP 403 — OTP code invalid or expired.
    """
    role = get_role_from_user(user)
    if role not in {"admin_kyc", "admin_ops"}:
        raise HTTPException(status_code=403, detail="Solo admin_kyc o admin_ops")

    otp = request.headers.get("X-MFA-Token", "").strip()
    if not otp:
        raise HTTPException(
            status_code=428,
            detail="MFA requerido: incluya el código OTP en el header X-MFA-Token",
        )

    user_id = user.get("user_id")
    async with AsyncSessionLocal() as session:
        service = AuthService(session=session, user_repository=UserRepository(session))
        try:
            valid = await service.verify_admin_mfa(user_id=str(user_id), otp=otp)
        except MFANotConfiguredError:
            raise HTTPException(
                status_code=428,
                detail="MFA no configurado. Configure su autenticador en POST /api/auth/mfa/setup",
            )
        except UserNotFoundError:
            raise HTTPException(status_code=401, detail="Not authenticated")

    if not valid:
        raise HTTPException(status_code=403, detail="Código MFA inválido o expirado")

    return user


def require_active_subscription(user: dict) -> None:
    """Raise HTTP 402 if a partner-role user has no active subscription.

    Clients (role='cliente') and admin roles are exempt.
    """
    if os.environ.get("SUBSCRIPTION_GATE_ENABLED", "").strip().lower() != "true":
        return

    role = get_role_from_user(user)
    if role not in _SUBSCRIPTION_REQUIRED_ROLES:
        return

    raw_expires = user.get("subscription_expires_at")
    if not raw_expires:
        raise HTTPException(status_code=402, detail=_SUBSCRIPTION_EXPIRED_MSG)

    try:
        exp_dt = datetime.fromisoformat(raw_expires)
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        raise HTTPException(status_code=402, detail=_SUBSCRIPTION_EXPIRED_MSG)

    if exp_dt <= datetime.now(timezone.utc):
        raise HTTPException(status_code=402, detail=_SUBSCRIPTION_EXPIRED_MSG)


async def require_subscription(
    user: dict = Depends(get_current_user),
) -> dict:
    """FastAPI dependency: authenticate + enforce active subscription for partner roles.

    Usage on any partner-only endpoint:
        @router.post("/accept")
        async def accept(user: dict = Depends(require_subscription)):
            ...
    """
    require_active_subscription(user)
    return user
