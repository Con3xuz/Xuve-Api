import os
import time

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from application.services.auth_service import (
    AccountBannedError,
    AccountPendingVerificationError,
    AuthService,
    AuthenticationError,
    DuplicateEmailError,
    DuplicatePhoneError,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    MFANotConfiguredError,
    RoleSwitchError,
    UnverifiedAccountError,
    UserNotFoundError,
)
from infrastructure.database import get_async_session
from infrastructure.repositories.user_repository import UserRepository
from models.user_models import (
    DriverProfileUpdate,
    ForgotPasswordRequest,
    GoogleSessionRequest,
    MFAVerifyRequest,
    PagoMovilProfileUpdate,
    ResetPasswordRequest,
    RoleSwitchRequest,
    UserCreate,
    UserLogin,
    UserProfileUpdate,
)
from utils.auth import get_current_user
from utils.rate_limiter import get_refresh_rate_limit_key, get_user_and_ip_rate_limit_key, limiter

router = APIRouter(prefix="/auth", tags=["Authentication"])
REGISTER_MIN_RESPONSE_SECONDS = float(
    os.environ.get("AUTH_REGISTER_MIN_RESPONSE_SECONDS", "0.6")
)
REGISTER_NEUTRAL_MESSAGE = (
    "Si los datos son correctos, recibirás un correo de confirmación."
)
ACCESS_TOKEN_TTL_MINUTES = int(os.environ.get("JWT_ACCESS_TOKEN_TTL_MINUTES", "15"))
REFRESH_TOKEN_TTL_DAYS = int(os.environ.get("JWT_REFRESH_TOKEN_TTL_DAYS", "7"))
ACCESS_COOKIE_MAX_AGE = ACCESS_TOKEN_TTL_MINUTES * 60
REFRESH_COOKIE_MAX_AGE = REFRESH_TOKEN_TTL_DAYS * 24 * 60 * 60
ACCESS_COOKIE_NAME = "access_token"
REFRESH_COOKIE_NAME = "refresh_token"
# Set COOKIE_DOMAIN in production (e.g. "example.com" for *.example.com).
# Leave unset in local dev — browser will scope the cookie to the exact request host.
COOKIE_DOMAIN: str | None = os.environ.get("COOKIE_DOMAIN") or None


def get_auth_service(
    session: AsyncSession = Depends(get_async_session),
) -> AuthService:
    return AuthService(session=session, user_repository=UserRepository(session))


def _set_auth_cookies(response: Response, *, access_token: str, refresh_token: str) -> None:
    is_secure = os.environ.get("ENVIRONMENT", "development") != "development"
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        max_age=ACCESS_COOKIE_MAX_AGE,
        path="/",
        domain=COOKIE_DOMAIN,
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=is_secure,
        samesite="strict" if is_secure else "lax",
        max_age=REFRESH_COOKIE_MAX_AGE,
        path="/",
        domain=COOKIE_DOMAIN,
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE_NAME, path="/")
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/")
    response.delete_cookie("session_token", path="/")


@limiter.limit("20/hour")
@router.post("/register")
async def register(
    request: Request,
    user_data: UserCreate,
    auth_service: AuthService = Depends(get_auth_service),
):
    started_at = time.perf_counter()
    register_kwargs: dict = {
        "email": user_data.email,
        "password": user_data.password,
        "name": user_data.name,
        "phone": user_data.phone,
        "user_agent": request.headers.get("User-Agent"),
        "ip_address": request.client.host if request.client else None,
    }
    if user_data.role and user_data.role != "cliente":
        register_kwargs["role"] = user_data.role
    if user_data.sub_role:
        register_kwargs["sub_role"] = user_data.sub_role

    try:
        await auth_service.register_user(**register_kwargs)
    except DuplicateEmailError:
        pass
    except DuplicatePhoneError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    elapsed = time.perf_counter() - started_at
    if elapsed < REGISTER_MIN_RESPONSE_SECONDS:
        await anyio.sleep(REGISTER_MIN_RESPONSE_SECONDS - elapsed)
    return JSONResponse(
        status_code=202,
        content={"message": REGISTER_NEUTRAL_MESSAGE},
    )


@limiter.limit("15/minute")
@router.post("/login")
async def login(
    request: Request,
    credentials: UserLogin,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
):
    try:
        user, access_token, refresh_token = await auth_service.login_user(
            email=credentials.email,
            password=credentials.password,
            user_agent=request.headers.get("User-Agent"),
            ip_address=request.client.host if request.client else None,
        )
    except AccountBannedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AccountPendingVerificationError as exc:
        raise HTTPException(
            status_code=403,
            detail="Cuenta pendiente de verificación. Revisa tu correo o solicita un nuevo enlace en POST /api/auth/resend-verification.",
        ) from exc
    except InvalidCredentialsError as exc:
        raise HTTPException(status_code=401, detail="Email o contraseña incorrectos") from exc

    _set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=refresh_token,
    )
    return {"user": user, "token": access_token, "refresh_token": refresh_token}


# REMINDER: DO NOT HARDCODE THE URL, OR ADD ANY FALLBACKS OR REDIRECT URLS, THIS BREAKS THE AUTH
@limiter.limit("15/minute")
@router.post("/google/session")
async def google_session(
    request: Request,
    body: GoogleSessionRequest,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
):
    session_id = body.session_id

    try:
        user, access_token, refresh_token = await auth_service.google_session_login(
            session_id=session_id,
            user_agent=request.headers.get("User-Agent"),
            ip_address=request.client.host if request.client else None,
        )
    except (UnverifiedAccountError, AccountBannedError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    _set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=refresh_token,
    )
    return {"user": user, "token": access_token, "refresh_token": refresh_token}


@limiter.limit("20/minute", key_func=get_refresh_rate_limit_key)
@router.post("/refresh")
async def refresh(
    request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
):
    refresh_token = (
        request.cookies.get(REFRESH_COOKIE_NAME)
        or (request.headers.get("X-Refresh-Token") or "").strip()
    )
    if not refresh_token:
        try:
            raw_body = await request.json()
            if isinstance(raw_body, dict):
                refresh_token = str(raw_body.get("refresh_token") or "").strip()
        except Exception:
            refresh_token = ""
    if not refresh_token:
        raise HTTPException(status_code=401, detail="Refresh token requerido")

    try:
        user, access_token, rotated_refresh_token = await auth_service.refresh_session(
            refresh_token=refresh_token,
            user_agent=request.headers.get("User-Agent"),
            ip_address=request.client.host if request.client else None,
        )
    except InvalidRefreshTokenError as exc:
        _clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Refresh token inválido") from exc
    except AuthenticationError as exc:
        _clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    _set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=rotated_refresh_token,
    )
    return {
        "user": user,
        "token": access_token,
        "refresh_token": rotated_refresh_token,
    }


@router.get("/me")
async def get_me(user: dict = Depends(get_current_user)):
    return user


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
):
    auth_header = request.headers.get("Authorization")
    access_token = None
    if auth_header and auth_header.startswith("Bearer "):
        access_token = auth_header.split(" ", maxsplit=1)[1].strip()
    if not access_token:
        access_token = request.cookies.get(ACCESS_COOKIE_NAME)

    refresh_token = (
        request.cookies.get(REFRESH_COOKIE_NAME)
        or (request.headers.get("X-Refresh-Token") or "").strip()
        or None
    )
    await auth_service.logout(access_token=access_token, refresh_token=refresh_token)
    _clear_auth_cookies(response)
    return {"message": "Logged out"}


@router.post("/switch-role")
async def switch_role(
    request: Request,
    body: RoleSwitchRequest,
    response: Response,
    user: dict = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
):
    """Activa o cambia el rol operativo actual del usuario (cliente, conductor, repartidor, comercio)."""
    try:
        updated_user, access_token, refresh_token = await auth_service.switch_active_role(
            user_id=user["user_id"],
            target_role=body.role,
            sub_role=body.sub_role,
            user_agent=request.headers.get("User-Agent"),
            ip_address=request.client.host if request.client else None,
        )
    except RoleSwitchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Usuario no encontrado") from exc

    _set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=refresh_token,
    )
    return {
        "message": f"Rol activo cambiado a {updated_user['role']}",
        "user": updated_user,
        "token": access_token,
        "refresh_token": refresh_token,
    }


@router.patch("/driver-profile")
async def patch_driver_profile(
    body: DriverProfileUpdate,
    user: dict = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
):
    """Actualiza los datos del vehículo del conductor o repartidor."""
    try:
        updated_user = await auth_service.update_driver_profile(
            user_id=user["user_id"],
            vehicle_type=body.vehicle_type,
            plate_number=body.plate_number,
            vehicle_brand=body.vehicle_brand,
            vehicle_model=body.vehicle_model,
            vehicle_year=body.vehicle_year,
            vehicle_color=body.vehicle_color,
            license_category=body.license_category,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Usuario no encontrado") from exc
    return {"message": "Perfil de vehículo actualizado", "user": updated_user}


@limiter.limit("5/minute")
@router.post("/forgot-password")
async def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    auth_service: AuthService = Depends(get_auth_service),
):
    return await auth_service.request_password_reset(email=body.email)


@limiter.limit("5/minute")
@router.post("/reset-password")
async def reset_password(
    request: Request,
    body: ResetPasswordRequest,
    auth_service: AuthService = Depends(get_auth_service),
):
    try:
        return await auth_service.reset_password(
            token=body.token,
            new_password=body.new_password,
        )
    except AuthenticationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@limiter.limit("5/minute")
@limiter.limit("3/hour")
@router.post("/resend-verification")
async def resend_verification(
    request: Request,
    auth_service: AuthService = Depends(get_auth_service),
):
    """Activate account directly (dev mode).
    TODO: replace body with email-token flow before production.
    Accepts: {"email": "user@example.com"}
    """
    import os as _os
    if _os.environ.get("ENVIRONMENT", "development") != "development":
        raise HTTPException(
            status_code=501,
            detail="Verificación por email no implementada en producción. Contacta al soporte.",
        )
    body = await request.json()
    email = str(body.get("email", "")).strip().lower()
    if not email:
        raise HTTPException(status_code=400, detail="email es requerido")
    try:
        from infrastructure.repositories.user_repository import UserRepository
        from infrastructure.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            repo = UserRepository(session)
            user_obj = await repo.get_user_by_email(email)
            if user_obj and not user_obj.is_active:
                user_obj.is_active = True
                await session.commit()
    except Exception:
        pass
    return JSONResponse(
        status_code=202,
        content={"message": "Si existe una cuenta pendiente con ese email, ha sido activada (modo dev)."},
    )


@router.post("/mfa/setup")
async def mfa_setup(
    request: Request,
    user: dict = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
):
    """Generate and store a TOTP secret for the authenticated user.

    Returns the base32 secret and an otpauth:// URI to be scanned by any
    RFC 6238-compatible authenticator app (Google Authenticator, Authy, etc.).
    Calling this endpoint again rotates the secret immediately — existing
    codes from the previous secret will stop working.
    """
    try:
        result = await auth_service.setup_mfa(user_id=user["user_id"])
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="User not found") from exc
    return result


@limiter.limit("5/minute")
@router.post("/mfa/verify")
async def mfa_verify(
    request: Request,
    body: MFAVerifyRequest,
    user: dict = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
):
    """Verify a 6-digit TOTP code against the user's stored MFA secret.

    Intended for confirming MFA setup or as a standalone verification check.
    For enforcing MFA on specific endpoints use the require_admin_mfa dependency.
    Body: {"otp": "123456"}
    """
    otp = body.otp

    try:
        valid = await auth_service.verify_admin_mfa(user_id=user["user_id"], otp=otp)
    except MFANotConfiguredError as exc:
        raise HTTPException(
            status_code=428,
            detail="MFA no configurado. Llame primero a POST /api/auth/mfa/setup",
        ) from exc
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="User not found") from exc

    if not valid:
        raise HTTPException(status_code=403, detail="Código MFA inválido o expirado")

    return {"verified": True}


@router.patch("/profile/pago-movil")
async def update_pago_movil_profile(
    body: PagoMovilProfileUpdate,
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
):
    """
    Configura los datos de Pago Móvil del usuario para cobros P2P.
    Campos: cedula, pago_movil_bank, phone.
    """
    import uuid  # noqa: PLC0415
    from sqlalchemy import select  # noqa: PLC0415
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415
    from infrastructure.models.identity import User  # noqa: PLC0415

    try:
        user_uuid = uuid.UUID(user["user_id"])
        result = await session.execute(
            select(User).where(User.id == user_uuid).with_for_update()
        )
        db_user = result.scalar_one_or_none()
        if not db_user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        if body.phone is not None:
            new_phone = body.phone.strip() or None
            if new_phone and new_phone != db_user.phone:
                dup = await session.execute(select(User.id).where(User.phone == new_phone))
                if dup.scalar_one_or_none() is not None:
                    raise HTTPException(
                        status_code=409,
                        detail="Este número de teléfono ya está registrado en otra cuenta",
                    )
            db_user.phone = new_phone
        if body.cedula is not None:
            db_user.cedula = body.cedula.strip() or None
        if body.pago_movil_bank is not None:
            db_user.pago_movil_bank = body.pago_movil_bank.strip() or None
        await session.commit()
    except HTTPException:
        raise
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Este número de teléfono ya está registrado en otra cuenta",
        ) from exc
    except Exception as exc:
        await session.rollback()
        raise HTTPException(status_code=500, detail="Error al actualizar datos de Pago Móvil") from exc

    return {
        "message": "Datos de Pago Móvil actualizados",
        "pago_movil": {
            "phone": db_user.phone,
            "bank": db_user.pago_movil_bank,
            "cedula": db_user.cedula,
        },
    }


@router.patch("/profile")
async def update_profile(
    body: UserProfileUpdate,
    user: dict = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
):
    """Update user profile (name, phone, picture)"""
    update_data = body.model_dump(exclude_none=True)

    picture = update_data.pop("picture", None)
    safe_avatar = picture if isinstance(picture, str) and picture.startswith("/api/uploads/") else None

    if not update_data and not safe_avatar:
        return user

    try:
        updated_user = await auth_service.update_profile(
            user_id=user["user_id"],
            name=update_data.get("name"),
            phone=update_data.get("phone"),
            avatar_url=safe_avatar,
        )
    except DuplicatePhoneError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="User not found") from exc

    return updated_user
