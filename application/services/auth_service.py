from __future__ import annotations

import base64 as _base64
import hashlib
import hmac as _hmac
import os
import secrets as _secrets
import struct as _struct
import time as _time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import bcrypt
import jwt
from dotenv import load_dotenv
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.canonical_contract import (
    CANONICAL_DEFAULT_ROLE,
    normalize_role_to_canonical_role,
)
from infrastructure.models.identity import User
from infrastructure.models.market import DeliveryAssignment
from infrastructure.models.mobility import Service
from infrastructure.models.wallet import Subscription, SubscriptionHistory
from infrastructure.repositories.kyc_repository import KYCRepository
from infrastructure.repositories.user_repository import UserRepository
from infrastructure.repositories.wallet_repository import WalletRepository
from utils.crypto import decrypt_field, encrypt_field
from utils.observability import get_logger
from utils.totp_guard import is_totp_replay, mark_totp_used

_KYC_STATUS_DB_TO_API: dict[str, str] = {
    "pendiente": "pending",
    "en_revision": "in_review",
    "aprobado": "approved",
    "rechazado": "rejected",
}

load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

JWT_SECRET = os.environ.get("JWT_SECRET")
if not JWT_SECRET:
    raise ValueError("JWT_SECRET environment variable must be set for security.")

GOOGLE_CLIENT_ID = (
    os.environ.get("GOOGLE_CLIENT_ID")
    or os.environ.get("GOOGLE_OAUTH_CLIENT_ID")
    or os.environ.get("EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID")
)
SELF_SERVICE_OPERATIONAL_ROLES = frozenset({"cliente", "conductor"})
PARTNER_OPERATIONAL_ROLES = frozenset({"conductor", "repartidor", "comercio"})
WELCOME_TRIAL_DAYS = 7
EMAIL_VERIFICATION_WINDOW_SECONDS = 1800  # 30 minutes per window (valid across current + previous = 30-60 min)

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_TTL_MINUTES = int(os.environ.get("JWT_ACCESS_TOKEN_TTL_MINUTES", "15"))
REFRESH_TOKEN_TTL_DAYS = int(os.environ.get("JWT_REFRESH_TOKEN_TTL_DAYS", "7"))
PASSWORD_RESET_TTL_MINUTES = int(os.environ.get("PASSWORD_RESET_TTL_MINUTES", "30"))
TOKEN_ISSUER = os.environ.get("JWT_ISSUER", "omni-superapp")
TOKEN_AUDIENCE = os.environ.get("JWT_AUDIENCE", "omni-superapp-client")
DEFAULT_ROLE_NAME = CANONICAL_DEFAULT_ROLE
logger = get_logger(__name__)


class AuthServiceError(Exception):
    """Base error for auth service."""


class DuplicateEmailError(AuthServiceError):
    pass


class DuplicatePhoneError(AuthServiceError):
    pass


class AccountBannedError(AuthServiceError):
    pass


class RoleSwitchError(AuthServiceError):
    pass


class InvalidCredentialsError(AuthServiceError):
    pass


class AuthenticationError(AuthServiceError):
    pass


class InvalidRefreshTokenError(AuthenticationError):
    pass


class UserNotFoundError(AuthServiceError):
    pass


class UnverifiedAccountError(AuthServiceError):
    """Raised when a Google login attempts to link to an unverified local account."""


class AccountPendingVerificationError(AuthServiceError):
    """Raised when a local email/password login is attempted on an unverified account."""


class MFANotConfiguredError(AuthServiceError):
    """Raised when MFA verification is requested but no secret is stored for the user."""


class AuthService:
    def __init__(self, session: AsyncSession, user_repository: UserRepository):
        self.session = session
        self.user_repository = user_repository

    @staticmethod
    def hash_password(password: str) -> str:
        return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

    @staticmethod
    def verify_password(password: str, hashed: str) -> bool:
        return bcrypt.checkpw(password.encode(), hashed.encode())

    @staticmethod
    def create_token(user_id: str, role: str) -> str:
        return AuthService.create_access_token(user_id=user_id, role=role)

    @staticmethod
    def create_access_token(user_id: str, role: str) -> str:
        issued_at = datetime.now(timezone.utc)
        canonical_role = normalize_role_to_canonical_role(
            role,
            logger=logger,
            context="auth.token_role_input",
        )
        payload = {
            "user_id": user_id,
            "sub": user_id,
            "role": canonical_role,
            "type": "access",
            "jti": uuid.uuid4().hex,
            "iat": issued_at,
            "n": uuid.uuid4().hex[:8],
            "exp": issued_at + timedelta(minutes=ACCESS_TOKEN_TTL_MINUTES),
            "iss": TOKEN_ISSUER,
            "aud": TOKEN_AUDIENCE,
        }
        return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

    @staticmethod
    def _create_refresh_token(user_id: str, role: str) -> tuple[str, datetime]:
        issued_at = datetime.now(timezone.utc)
        canonical_role = normalize_role_to_canonical_role(
            role,
            logger=logger,
            context="auth.refresh_role_input",
        )
        expires_at = issued_at + timedelta(days=REFRESH_TOKEN_TTL_DAYS)
        payload = {
            "user_id": user_id,
            "sub": user_id,
            "role": canonical_role,
            "type": "refresh",
            "jti": uuid.uuid4().hex,
            "iat": issued_at,
            "n": uuid.uuid4().hex[:8],
            "exp": expires_at,
            "iss": TOKEN_ISSUER,
            "aud": TOKEN_AUDIENCE,
        }
        return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM), expires_at

    async def _ensure_principal_wallet(self, user_id: uuid.UUID):
        wallet_repository = WalletRepository(self.session)
        existing_wallet = await wallet_repository.get_wallet_by_user_id(
            user_id=user_id,
            wallet_type="principal",
            for_update=True,
        )
        if existing_wallet:
            return existing_wallet
        return await wallet_repository.create_wallet(
            user_id=user_id,
            wallet_type="principal",
            currency_code="USD",
        )

    async def _ensure_role_assigned(self, user_id: uuid.UUID, role_name: str, description: str = ""):
        role = await self.user_repository.get_role_by_name(role_name)
        if not role:
            role = await self.user_repository.create_role(
                role_name,
                description or f"Rol {role_name}",
            )
        await self.user_repository.assign_role(user_id, role.id)
        return role

    async def _ensure_partner_onboarding_defaults(
        self,
        *,
        user_id: uuid.UUID,
        wallet_id: uuid.UUID | None,
        target_role: str,
        sub_role: str | None = None,
    ) -> None:
        if target_role in {"conductor", "repartidor"}:
            default_vtype = sub_role or ("mototaxi" if target_role == "conductor" else "moto_delivery")
            await self.user_repository.upsert_driver_profile(
                user_id=user_id,
                vehicle_type=default_vtype,
            )

        if target_role in PARTNER_OPERATIONAL_ROLES:
            stmt_any_sub = (
                select(Subscription.id)
                .where(Subscription.user_id == user_id)
                .limit(1)
            )
            res_sub = await self.session.execute(stmt_any_sub)
            if res_sub.scalar_one_or_none() is None:
                now = datetime.now(timezone.utc)
                trial = Subscription(
                    user_id=user_id,
                    wallet_id=wallet_id,
                    plan_code="welcome_trial_7d",
                    status="activa",
                    amount=Decimal("0.00"),
                    billing_cycle="diaria",
                    started_at=now,
                    next_billing_at=now + timedelta(days=WELCOME_TRIAL_DAYS),
                )
                self.session.add(trial)
                await self.session.flush()
                self.session.add(
                    SubscriptionHistory(
                        subscription_id=trial.id,
                        event_type="welcome_trial_activated",
                        old_status=None,
                        new_status="activa",
                        notes=f"Pase de bienvenida de {WELCOME_TRIAL_DAYS} días activado automáticamente",
                    )
                )
                await self.session.flush()

    @staticmethod
    def _is_email_verification_required() -> bool:
        return os.environ.get("REQUIRE_EMAIL_VERIFICATION", "true").strip().lower() != "false"

    @staticmethod
    def _generate_email_verification_code(
        *,
        user_id: str,
        password_hash: str,
        window_offset: int = 0,
    ) -> str:
        bucket = (int(_time.time()) // EMAIL_VERIFICATION_WINDOW_SECONDS) + window_offset
        msg = f"email_verify:{user_id}:{AuthService._password_hash_fingerprint(password_hash)}:{bucket}".encode("utf-8")
        digest = _hmac.new(JWT_SECRET.encode("utf-8"), msg, hashlib.sha256).digest()
        code_int = int.from_bytes(digest[:4], "big") % 1_000_000
        return str(code_int).zfill(6)

    @staticmethod
    def _send_email_via_webhook(*, recipient: str, subject: str, text_body: str, sender_name: str) -> bool:
        webhook_url = os.environ.get("EMAIL_WEBHOOK_URL", "").strip()
        if not webhook_url:
            return False

        import httpx

        webhook_secret = os.environ.get("EMAIL_WEBHOOK_SECRET", "").strip()
        response = httpx.post(
            webhook_url,
            json={
                "secret": webhook_secret,
                "to": recipient,
                "subject": subject,
                "body": text_body,
                "name": sender_name,
            },
            timeout=15.0,
            follow_redirects=True,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Email webhook error {response.status_code}: {response.text[:200]}")
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("ok") is False:
                raise RuntimeError(f"Email webhook rejected: {payload.get('error', 'unknown')}")
        except ValueError:
            pass
        return True

    @staticmethod
    def _send_email_via_brevo(*, recipient: str, subject: str, text_body: str, sender_email: str, sender_name: str) -> bool:
        api_key = os.environ.get("BREVO_API_KEY", "").strip()
        if not api_key:
            return False

        import httpx

        response = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "sender": {"name": sender_name, "email": sender_email},
                "to": [{"email": recipient}],
                "subject": subject,
                "textContent": text_body,
            },
            timeout=10.0,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Brevo API error {response.status_code}: {response.text[:200]}")
        return True

    @staticmethod
    def _send_email_via_resend(*, recipient: str, subject: str, text_body: str, sender_email: str, sender_name: str) -> bool:
        api_key = os.environ.get("RESEND_API_KEY", "").strip()
        if not api_key:
            return False

        import httpx

        response = httpx.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "from": f"{sender_name} <{sender_email}>",
                "to": [recipient],
                "subject": subject,
                "text": text_body,
            },
            timeout=10.0,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Resend API error {response.status_code}: {response.text[:200]}")
        return True

    @staticmethod
    def _send_email_sync(*, recipient: str, subject: str, text_body: str) -> bool:
        smtp_user = os.environ.get("SMTP_USER", "").strip()
        sender_email = (
            os.environ.get("EMAIL_FROM", "").strip()
            or os.environ.get("SMTP_FROM", "").strip()
            or smtp_user
            or "no-reply@xuve.net"
        )
        sender_name = (
            os.environ.get("EMAIL_FROM_NAME", "").strip()
            or os.environ.get("SMTP_FROM_NAME", "").strip()
            or "Xuve"
        )

        # 0. Generic HTTPS Email Webhook (e.g. Google Apps Script — port 443, never blocked by Render)
        if os.environ.get("EMAIL_WEBHOOK_URL", "").strip():
            return AuthService._send_email_via_webhook(
                recipient=recipient,
                subject=subject,
                text_body=text_body,
                sender_name=sender_name,
            )

        # 1. Brevo HTTP API (port 443 — works on Render Free Tier where SMTP is blocked)
        if os.environ.get("BREVO_API_KEY", "").strip():
            return AuthService._send_email_via_brevo(
                recipient=recipient,
                subject=subject,
                text_body=text_body,
                sender_email=sender_email,
                sender_name=sender_name,
            )

        # 2. Resend HTTP API (port 443 — works on Render Free Tier where SMTP is blocked)
        if os.environ.get("RESEND_API_KEY", "").strip():
            return AuthService._send_email_via_resend(
                recipient=recipient,
                subject=subject,
                text_body=text_body,
                sender_email=sender_email,
                sender_name=sender_name,
            )

        # 3. SMTP fallback (requires outbound port 587/465 access)
        smtp_host = os.environ.get("SMTP_HOST", "").strip()
        if not smtp_host:
            return False

        import smtplib
        from email.message import EmailMessage

        smtp_port = int(os.environ.get("SMTP_PORT", "587"))
        smtp_password = os.environ.get("SMTP_PASSWORD", "")

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = f"{sender_name} <{sender_email}>"
        msg["To"] = recipient
        msg.set_content(text_body)

        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=8) as server:
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=8) as server:
                server.ehlo()
                if smtp_port in (587, 25):
                    server.starttls()
                    server.ehlo()
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg)
        return True

    @staticmethod
    def _send_verification_email_sync(*, recipient: str, name: str, code: str) -> bool:
        greeting = f"Hola {name}," if name else "Hola,"
        return AuthService._send_email_sync(
            recipient=recipient,
            subject=f"Tu código de verificación de Xuve: {code}",
            text_body=(
                f"{greeting}\n\n"
                f"Gracias por registrarte en Xuve. Ingresa el siguiente código en la app para confirmar tu correo:\n\n"
                f"    {code}\n\n"
                "Este código es válido por 30 minutos.\n"
                "Si no creaste esta cuenta, puedes ignorar este mensaje."
            ),
        )

    def _schedule_verification_email(self, *, user_id: str, email: str, full_name: str, password_hash: str) -> None:
        """Fire-and-forget email dispatch so /register and /resend-verification never stall on mail I/O."""
        import asyncio

        code = self._generate_email_verification_code(
            user_id=user_id,
            password_hash=password_hash,
        )

        async def _runner() -> None:
            sent = False
            try:
                sent = await asyncio.to_thread(
                    self._send_verification_email_sync,
                    recipient=email,
                    name=full_name,
                    code=code,
                )
                logger.info(
                    "auth.email_verification.dispatched",
                    extra={
                        "extra_fields": {
                            "event": "auth.email_verification.dispatched",
                            "user_id": user_id,
                            "email_dispatched": sent,
                        }
                    },
                )
            except Exception as exc:
                logger.warning(
                    "auth.email_verification.send_failed",
                    extra={
                        "extra_fields": {
                            "event": "auth.email_verification.send_failed",
                            "user_id": user_id,
                            "error": str(exc),
                        }
                    },
                )
            if not sent and os.environ.get("ENVIRONMENT", "development") == "development":
                logger.info(
                    "auth.email_verification.dev_code",
                    extra={
                        "extra_fields": {
                            "event": "auth.email_verification.dev_code",
                            "email": email,
                            "code": code,
                        }
                    },
                )

        asyncio.create_task(_runner())

    async def _dispatch_verification_email(self, *, user: User) -> bool:
        self._schedule_verification_email(
            user_id=str(user.id),
            email=user.email,
            full_name=user.full_name or "",
            password_hash=user.password_hash,
        )
        return True

    async def verify_email_code(self, *, email: str, code: str) -> dict[str, Any]:
        normalized_email = email.strip().lower()
        provided = code.strip()
        user = await self.user_repository.get_user_by_email(normalized_email)
        if not user or self._is_user_banned(user):
            raise AuthenticationError("Código de verificación inválido o expirado")
        if user.is_active:
            return {
                "verified": True,
                "message": "Tu correo ya estaba verificado. Puedes iniciar sesión.",
            }

        valid = False
        for offset in (0, -1):
            expected = self._generate_email_verification_code(
                user_id=str(user.id),
                password_hash=user.password_hash,
                window_offset=offset,
            )
            if _hmac.compare_digest(expected, provided):
                valid = True
                break

        if not valid:
            raise AuthenticationError("Código de verificación inválido o expirado")

        try:
            user.is_active = True
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        logger.info(
            "auth.email_verification.completed",
            extra={"extra_fields": {"event": "auth.email_verification.completed", "user_id": str(user.id)}},
        )
        return {
            "verified": True,
            "message": "Correo verificado correctamente. Ya puedes iniciar sesión.",
        }

    async def resend_verification_email(self, *, email: str) -> dict[str, Any]:
        normalized_email = email.strip().lower()
        user = await self.user_repository.get_user_by_email(normalized_email)
        if user and not user.is_active and not self._is_user_banned(user):
            await self._dispatch_verification_email(user=user)
        return {
            "message": "Si existe una cuenta pendiente con ese correo, te enviamos un nuevo código de verificación."
        }

    @staticmethod
    def _is_user_banned(user: User) -> bool:
        return bool(getattr(user, "is_banned", False)) or int(getattr(user, "strikes", 0) or 0) >= 3

    async def register_user(
        self,
        *,
        email: str,
        password: str,
        name: str,
        phone: str | None,
        role: str | None = None,
        sub_role: str | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> dict[str, Any]:
        _ = user_agent
        _ = ip_address
        normalized_email = email.strip().lower()
        normalized_phone = phone.strip() if isinstance(phone, str) and phone.strip() else None
        target_role = self._to_canonical_role((role or DEFAULT_ROLE_NAME).strip().lower())
        if target_role not in SELF_SERVICE_OPERATIONAL_ROLES:
            target_role = DEFAULT_ROLE_NAME

        existing = await self.user_repository.get_user_by_email(normalized_email)
        if existing:
            raise DuplicateEmailError("Email already registered")

        if normalized_phone:
            existing_phone = await self.user_repository.get_user_by_phone(normalized_phone)
            if existing_phone:
                raise DuplicatePhoneError("Este número de teléfono ya está registrado en otra cuenta")

        try:
            password_hash = self.hash_password(password)
            auto_activate = not self._is_email_verification_required()
            user = await self.user_repository.create_user(
                email=normalized_email,
                password_hash=password_hash,
                full_name=name,
                phone=normalized_phone,
                is_active=auto_activate,
                active_role=target_role,
                sub_role=sub_role,
            )

            await self._ensure_role_assigned(user.id, DEFAULT_ROLE_NAME, "Rol base para clientes")
            if target_role != DEFAULT_ROLE_NAME:
                await self._ensure_role_assigned(user.id, target_role, f"Rol operativo {target_role}")

            wallet = await self._ensure_principal_wallet(user.id)
            await self._ensure_partner_onboarding_defaults(
                user_id=user.id,
                wallet_id=wallet.id if wallet else None,
                target_role=target_role,
                sub_role=sub_role,
            )
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            lower_msg = str(exc).lower()
            if "uq_users_email" in lower_msg or "users_email_key" in lower_msg:
                raise DuplicateEmailError("Email already registered") from exc
            if "uq_users_phone" in lower_msg or "users_phone_key" in lower_msg:
                raise DuplicatePhoneError("Este número de teléfono ya está registrado en otra cuenta") from exc
            raise
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.user_repository.get_user_by_id(user.id)
        if not refreshed:
            raise UserNotFoundError("User not found after registration")
        if not refreshed.is_active:
            await self._dispatch_verification_email(user=refreshed)
        return {
            "user_id": str(refreshed.id),
            "email": refreshed.email,
            "role": target_role,
            "registered": True,
            "verification_required": not refreshed.is_active,
        }

    async def login_user(
        self,
        *,
        email: str,
        password: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[dict[str, Any], str, str]:
        user = await self.user_repository.get_user_by_email(email.strip().lower())
        if not user or not self.verify_password(password, user.password_hash):
            raise InvalidCredentialsError("Invalid credentials")
        if self._is_user_banned(user):
            raise AccountBannedError(
                getattr(user, "ban_reason", None)
                or "Tu cuenta ha sido suspendida por incumplimiento de normas."
            )
        if not user.is_active:
            if self._is_email_verification_required():
                raise AccountPendingVerificationError("Account pending email verification")
            user.is_active = True

        role_name = await self._resolve_primary_role(user)
        api_role = self._to_canonical_role(role_name)
        access_token = self.create_access_token(str(user.id), api_role)
        refresh_token, refresh_expires_at = self._create_refresh_token(str(user.id), api_role)

        try:
            await self._ensure_principal_wallet(user.id)
            await self.user_repository.create_session(
                user_id=user.id,
                session_token=self._hash_token(refresh_token),
                expires_at=refresh_expires_at,
                user_agent=user_agent,
                ip_address=ip_address,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.user_repository.get_user_by_id(user.id)
        if not refreshed:
            raise UserNotFoundError("User not found")
        return await self._serialize_user(refreshed), access_token, refresh_token

    async def google_session_login(
        self,
        *,
        session_id: str,
        role: str | None = None,
        sub_role: str | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[dict[str, Any], str, str, bool]:
        allowed_client_ids = [
            cid.strip()
            for cid in (GOOGLE_CLIENT_ID or "").split(",")
            if cid.strip()
        ]
        if not allowed_client_ids:
            raise AuthenticationError("Invalid session (Server configuration error)")

        id_info = None
        last_exc: Exception | None = None
        for client_id in allowed_client_ids:
            try:
                id_info = id_token.verify_oauth2_token(
                    session_id,
                    google_requests.Request(),
                    client_id,
                )
                break
            except ValueError as exc:
                last_exc = exc
        if id_info is None:
            raise AuthenticationError("Invalid session token") from last_exc

        if not id_info.get("email_verified"):
            raise AuthenticationError("Google account email not verified")

        email = str(id_info.get("email", "")).strip().lower()
        if not email:
            raise AuthenticationError("Invalid session token")
        picture_url = str(id_info.get("picture", "")).strip() or None

        requested_role = (role or "").strip().lower()
        target_role = requested_role if requested_role in {"cliente", "conductor"} else DEFAULT_ROLE_NAME
        normalized_sub_role = (
            (sub_role or "").strip().lower() or "carro_particular"
            if target_role == "conductor"
            else None
        )

        is_new_user = False
        try:
            user = await self.user_repository.get_user_by_email(email)
            if user and self._is_user_banned(user):
                raise AccountBannedError(
                    getattr(user, "ban_reason", None)
                    or "Tu cuenta ha sido suspendida por incumplimiento de normas."
                )
            if user and not user.is_active:
                if self._is_email_verification_required():
                    raise UnverifiedAccountError(
                        "Esta cuenta fue registrada localmente y aún no ha sido verificada. "
                        "Por favor verifica tu cuenta local antes de iniciar sesión con Google."
                    )
                user.is_active = True
            if user and picture_url and not getattr(user, "avatar_url", None):
                user.avatar_url = picture_url
            if not user:
                is_new_user = True
                user = await self.user_repository.create_user(
                    email=email,
                    password_hash=self.hash_password(uuid.uuid4().hex),
                    full_name=id_info.get("name", ""),
                    phone=None,
                    is_active=True,
                    active_role=target_role,
                    sub_role=normalized_sub_role,
                    avatar_url=picture_url,
                )
                await self._ensure_role_assigned(user.id, DEFAULT_ROLE_NAME, "Rol base para clientes")
                if target_role == "conductor":
                    await self._ensure_role_assigned(user.id, "conductor", "Rol para conductores")
                    await self.user_repository.upsert_driver_profile(
                        user_id=user.id,
                        vehicle_type=normalized_sub_role or "carro_particular",
                    )

            await self._ensure_principal_wallet(user.id)

            role_name = await self._resolve_primary_role(user)
            api_role = self._to_canonical_role(role_name)
            access_token = self.create_access_token(str(user.id), api_role)
            refresh_token, refresh_expires_at = self._create_refresh_token(
                str(user.id),
                api_role,
            )

            await self.user_repository.create_session(
                user_id=user.id,
                session_token=self._hash_token(refresh_token),
                expires_at=refresh_expires_at,
                user_agent=user_agent,
                ip_address=ip_address,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.user_repository.get_user_by_id(user.id)
        if not refreshed:
            raise UserNotFoundError("User not found")
        return await self._serialize_user(refreshed), access_token, refresh_token, is_new_user

    async def refresh_session(
        self,
        *,
        refresh_token: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[dict[str, Any], str, str]:
        payload = self._decode_token(refresh_token, allow_legacy=False)
        if payload.get("type") != "refresh":
            raise InvalidRefreshTokenError("Invalid refresh token")

        token_hash = self._hash_token(refresh_token)
        now = datetime.now(timezone.utc)
        session_row = await self.user_repository.get_session_by_token(
            token_hash,
            for_update=True,
        )
        if session_row is None:
            raise InvalidRefreshTokenError("Refresh session not found")
        if session_row.revoked_at is not None or session_row.expires_at < now:
            raise InvalidRefreshTokenError("Refresh token expired")
        if not session_row.user or not session_row.user.is_active or self._is_user_banned(session_row.user):
            raise InvalidRefreshTokenError("User not found")

        try:
            await self.user_repository.revoke_session(session=session_row, revoked_at=now)
            role_name = await self._resolve_primary_role(session_row.user)
            api_role = self._to_canonical_role(role_name)
            access_token = self.create_access_token(str(session_row.user.id), api_role)
            new_refresh_token, new_refresh_expires_at = self._create_refresh_token(
                str(session_row.user.id),
                api_role,
            )
            await self.user_repository.create_session(
                user_id=session_row.user.id,
                session_token=self._hash_token(new_refresh_token),
                expires_at=new_refresh_expires_at,
                user_agent=user_agent,
                ip_address=ip_address,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.user_repository.get_user_by_id(session_row.user.id)
        if not refreshed:
            raise UserNotFoundError("User not found")
        return await self._serialize_user(refreshed), access_token, new_refresh_token

    async def logout(
        self,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
    ) -> None:
        if not access_token and not refresh_token:
            return
        try:
            now = datetime.now(timezone.utc)
            has_mutation = False

            if refresh_token:
                revoked = await self.user_repository.revoke_session_by_token(
                    session_token=self._hash_token(refresh_token),
                    revoked_at=now,
                )
                has_mutation = has_mutation or revoked is not None

            if access_token:
                try:
                    payload = self._decode_token(
                        access_token,
                        verify_exp=False,
                        allow_legacy=True,
                    )
                except AuthenticationError:
                    payload = {}
                if payload and not payload.get("_legacy"):
                    jti = payload.get("jti")
                    token_type = payload.get("type")
                    exp_dt = self._decode_payload_exp(payload)
                    if (
                        isinstance(jti, str)
                        and jti
                        and token_type == "access"
                        and exp_dt >= now
                    ):
                        await self.user_repository.denylist_token_jti(
                            jti=jti,
                            token_type="access",
                            expires_at=exp_dt,
                            reason="logout",
                            revoked_at=now,
                        )
                        has_mutation = True

            if has_mutation:
                await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def authenticate_token(self, token: str) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        payload = self._decode_token(token)

        if payload.get("type") != "access":
            raise AuthenticationError("Invalid token type")

        jti = payload.get("jti")
        if not isinstance(jti, str) or not jti:
            raise AuthenticationError("Invalid token")
        if await self.user_repository.is_token_jti_denylisted(
            jti=jti,
            token_type="access",
            at_time=now,
        ):
            raise AuthenticationError("Token revoked")

        user_id = payload.get("sub") or payload.get("user_id")
        user_uuid = self._parse_uuid(user_id)
        user = await self.user_repository.get_user_by_id(user_uuid)
        if not user or not user.is_active or self._is_user_banned(user):
            raise AuthenticationError("User not found")
        return await self._serialize_user(user)

    async def switch_active_role(
        self,
        *,
        user_id: str,
        target_role: str,
        sub_role: str | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[dict[str, Any], str, str]:
        user_uuid = self._parse_uuid(user_id)
        user = await self.user_repository.get_user_by_id(user_uuid)
        if not user or not user.is_active or self._is_user_banned(user):
            raise UserNotFoundError("User not found")

        canonical_target = self._to_canonical_role(target_role.strip().lower())
        existing_roles = {
            self._to_canonical_role(rn)
            for rn in await self.user_repository.list_user_role_names(user)
        }
        if (
            canonical_target not in SELF_SERVICE_OPERATIONAL_ROLES
            and canonical_target not in existing_roles
        ):
            raise RoleSwitchError(f"No tienes permiso para activar el rol '{canonical_target}'")

        try:
            await self._ensure_role_assigned(user.id, DEFAULT_ROLE_NAME, "Rol base para clientes")
            if canonical_target not in existing_roles:
                await self._ensure_role_assigned(
                    user.id,
                    canonical_target,
                    f"Rol operativo {canonical_target}",
                )

            user.active_role = canonical_target
            if sub_role is not None:
                user.sub_role = sub_role

            wallet = await self._ensure_principal_wallet(user.id)
            await self._ensure_partner_onboarding_defaults(
                user_id=user.id,
                wallet_id=wallet.id if wallet else None,
                target_role=canonical_target,
                sub_role=sub_role,
            )

            access_token = self.create_access_token(str(user.id), canonical_target)
            refresh_token, refresh_expires_at = self._create_refresh_token(
                str(user.id),
                canonical_target,
            )
            await self.user_repository.create_session(
                user_id=user.id,
                session_token=self._hash_token(refresh_token),
                expires_at=refresh_expires_at,
                user_agent=user_agent,
                ip_address=ip_address,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.user_repository.get_user_by_id(user.id)
        if not refreshed:
            raise UserNotFoundError("User not found")
        return await self._serialize_user(refreshed), access_token, refresh_token

    async def update_driver_profile(
        self,
        *,
        user_id: str,
        vehicle_type: str | None = None,
        plate_number: str | None = None,
        vehicle_brand: str | None = None,
        vehicle_model: str | None = None,
        vehicle_year: int | None = None,
        vehicle_color: str | None = None,
        license_category: str | None = None,
        vehicle_photo_url: str | None = None,
    ) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        user = await self.user_repository.get_user_by_id(user_uuid)
        if not user:
            raise UserNotFoundError("User not found")

        try:
            await self.user_repository.upsert_driver_profile(
                user_id=user.id,
                vehicle_type=vehicle_type,
                plate_number=plate_number,
                vehicle_brand=vehicle_brand,
                vehicle_model=vehicle_model,
                vehicle_year=vehicle_year,
                vehicle_color=vehicle_color,
                license_category=license_category,
                vehicle_photo_url=vehicle_photo_url,
                submit_for_verification=bool(plate_number and vehicle_photo_url),
            )
            if vehicle_type:
                user.sub_role = vehicle_type
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.user_repository.get_user_by_id(user.id)
        if not refreshed:
            raise UserNotFoundError("User not found")
        return await self._serialize_user(refreshed)

    async def update_profile(
        self,
        *,
        user_id: str,
        name: str | None = None,
        phone: str | None = None,
        avatar_url: str | None = None,
    ) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        user = await self.user_repository.get_user_by_id(user_uuid)
        if not user:
            raise UserNotFoundError("User not found")

        normalized_phone = phone.strip() if isinstance(phone, str) and phone.strip() else None
        if normalized_phone and normalized_phone != user.phone:
            existing_phone = await self.user_repository.get_user_by_phone(normalized_phone)
            if existing_phone and existing_phone.id != user.id:
                raise DuplicatePhoneError("Este número de teléfono ya está registrado en otra cuenta")

        try:
            updated = await self.user_repository.update_user_profile(
                user,
                full_name=name if name is not None else None,
                phone=normalized_phone if phone is not None else None,
                avatar_url=avatar_url if avatar_url is not None else None,
            )
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            if "uq_users_phone" in str(exc).lower() or "users_phone_key" in str(exc).lower():
                raise DuplicatePhoneError("Este número de teléfono ya está registrado en otra cuenta") from exc
            raise
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.user_repository.get_user_by_id(updated.id)
        return await self._serialize_user(refreshed or updated)

    async def _resolve_primary_role(self, user: User) -> str:
        role_names = await self.user_repository.list_user_role_names(user)
        canonical_names = [self._to_canonical_role(rn) for rn in role_names if rn]
        active = getattr(user, "active_role", None)
        if active:
            canonical_active = self._to_canonical_role(active)
            if not canonical_names or canonical_active in canonical_names:
                return canonical_active
        for preferred in ("admin", "admin_ops", "admin_kyc", "conductor", "repartidor", "comercio"):
            if preferred in canonical_names:
                return preferred
        if canonical_names:
            return canonical_names[0]
        return DEFAULT_ROLE_NAME

    async def _serialize_user(self, user: User) -> dict[str, Any]:
        role_names: list[str] = []
        if user.user_roles:
            for ur in user.user_roles:
                if ur and ur.role and ur.role.name:
                    cn = self._to_canonical_role(ur.role.name)
                    if cn not in role_names:
                        role_names.append(cn)
        if DEFAULT_ROLE_NAME not in role_names:
            role_names.insert(0, DEFAULT_ROLE_NAME)

        active_attr = getattr(user, "active_role", None)
        if active_attr:
            primary_role = self._to_canonical_role(active_attr)
            if primary_role not in role_names:
                role_names.append(primary_role)
        else:
            non_client = [r for r in role_names if r != DEFAULT_ROLE_NAME]
            primary_role = non_client[0] if non_client else DEFAULT_ROLE_NAME

        wallet_repo = WalletRepository(self.session)
        wallet = await wallet_repo.get_wallet_by_user_id(
            user_id=user.id,
            wallet_type="principal",
        )
        wallet_balance = float(wallet.balance) if wallet else 0.0
        wallet_held = (
            float(await wallet_repo.get_active_holds_total(wallet_id=wallet.id))
            if wallet
            else 0.0
        )

        kyc_repo = KYCRepository(self.session)
        latest_kyc = await kyc_repo.get_latest_request_for_user(
            user_id=user.id,
            include_documents=False,
            include_reviews=False,
        )
        kyc_status = (
            _KYC_STATUS_DB_TO_API.get(latest_kyc.status, "pending")
            if latest_kyc
            else "none"
        )

        stmt_rides = select(func.count()).select_from(Service).where(
            or_(Service.client_id == user.id, Service.assigned_driver_id == user.id),
            Service.status == "finalizado",
        )
        result_rides = await self.session.execute(stmt_rides)
        ride_trips: int = result_rides.scalar_one() or 0

        stmt_deliv = select(func.count()).select_from(DeliveryAssignment).where(
            DeliveryAssignment.driver_id == user.id,
            DeliveryAssignment.status == "entregada",
        )
        result_deliv = await self.session.execute(stmt_deliv)
        delivery_trips: int = result_deliv.scalar_one() or 0
        total_trips = ride_trips + delivery_trips

        stmt_sub = (
            select(Subscription.next_billing_at)
            .where(
                Subscription.user_id == user.id,
                Subscription.status == "activa",
            )
            .order_by(Subscription.next_billing_at.desc())
            .limit(1)
        )
        result_sub = await self.session.execute(stmt_sub)
        sub_expires: datetime | None = result_sub.scalar_one_or_none()

        driver_prof = None
        try:
            from sqlalchemy import inspect as _sa_inspect
            if "driver_profile" not in _sa_inspect(user).unloaded:
                driver_prof = user.driver_profile
        except Exception:
            driver_prof = None

        vehicle_data = None
        if driver_prof is not None:
            vehicle_data = {
                "vehicle_type": driver_prof.vehicle_type,
                "plate_number": driver_prof.plate_number,
                "vehicle_brand": driver_prof.vehicle_brand,
                "vehicle_model": driver_prof.vehicle_model,
                "vehicle_year": driver_prof.vehicle_year,
                "vehicle_color": driver_prof.vehicle_color,
                "license_category": driver_prof.license_category,
                "vehicle_photo_url": getattr(driver_prof, "vehicle_photo_url", None),
                "verification_status": getattr(driver_prof, "verification_status", "unsubmitted"),
                "verification_rejection_reason": getattr(driver_prof, "verification_rejection_reason", None),
                "verified_at": (
                    driver_prof.verified_at.isoformat()
                    if getattr(driver_prof, "verified_at", None)
                    else None
                ),
                "is_verified": bool(driver_prof.is_verified),
            }

        raw_rating = getattr(user, "rating_avg", None)
        avg_rating = float(raw_rating) if raw_rating is not None else 5.0

        return {
            "user_id": str(user.id),
            "email": user.email,
            "name": user.full_name or "",
            "phone": user.phone,
            "picture": getattr(user, "avatar_url", None),
            "role": primary_role,
            "roles": role_names,
            "sub_role": getattr(user, "sub_role", None) or (driver_prof.vehicle_type if driver_prof else None),
            "wallet_balance": wallet_balance,
            "wallet_held": wallet_held,
            "status": "banned" if self._is_user_banned(user) else ("active" if user.is_active else "inactive"),
            "kyc_status": kyc_status,
            "avg_rating": round(avg_rating, 2),
            "total_ratings": int(getattr(user, "total_ratings", 0) or 0),
            "strikes": int(getattr(user, "strikes", 0) or 0),
            "total_trips": total_trips,
            "pago_movil": {
                "phone": user.phone,
                "bank": getattr(user, "pago_movil_bank", None),
                "cedula": user.cedula,
                "cedula_last4": getattr(user, "cedula_last4", None),
            },
            "vehicle": vehicle_data,
            "subscription_expires_at": sub_expires.isoformat() if sub_expires else None,
            "created_at": user.created_at.isoformat() if user.created_at else None,
        }

    @staticmethod
    def _parse_uuid(raw_value: Any) -> uuid.UUID:
        if raw_value is None:
            raise AuthenticationError("Invalid token")
        try:
            return uuid.UUID(str(raw_value))
        except (ValueError, TypeError) as exc:
            raise AuthenticationError("Invalid token") from exc

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _decode_payload_exp(payload: dict[str, Any]) -> datetime:
        exp = payload.get("exp")
        if isinstance(exp, datetime):
            if exp.tzinfo is None:
                return exp.replace(tzinfo=timezone.utc)
            return exp
        if isinstance(exp, (int, float)):
            return datetime.fromtimestamp(exp, tz=timezone.utc)
        raise AuthenticationError("Invalid token")

    @staticmethod
    def _decode_token(
        token: str,
        *,
        verify_exp: bool = True,
        allow_legacy: bool = False,  # kept for call-site compatibility; legacy path removed
    ) -> dict[str, Any]:
        options = {"verify_exp": verify_exp}
        try:
            return jwt.decode(
                token,
                JWT_SECRET,
                algorithms=[JWT_ALGORITHM],
                options=options,
                issuer=TOKEN_ISSUER,
                audience=TOKEN_AUDIENCE,
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("Token expired") from exc
        except jwt.InvalidTokenError as exc:
            raise AuthenticationError("Invalid token") from exc

    # ── MFA / TOTP ────────────────────────────────────────────────────────────

    @staticmethod
    def generate_mfa_secret() -> str:
        """Return a cryptographically random base32 TOTP secret (160 bits / 32 chars)."""
        return _base64.b32encode(_secrets.token_bytes(20)).decode()

    @staticmethod
    def _verify_totp(secret_b32: str, otp: str, *, window: int = 1) -> bool:
        """RFC 6238 TOTP validation using stdlib only. No external dependencies.

        window=1 allows ±1 step (±30 s) of clock drift.
        Returns True only if otp matches one of the valid codes for the current window.
        """
        provided = otp.strip()
        if len(provided) != 6 or not provided.isdigit():
            return False
        try:
            key = _base64.b32decode(secret_b32.upper().replace(" ", ""))
        except Exception:
            return False

        counter = int(_time.time()) // 30
        for delta in range(-window, window + 1):
            msg = _struct.pack(">Q", max(0, counter + delta))
            h = _hmac.new(key, msg, "sha1").digest()
            offset = h[-1] & 0x0F
            raw = _struct.unpack(">I", h[offset : offset + 4])[0]
            code = str((raw & 0x7FFFFFFF) % 1_000_000).zfill(6)
            if _hmac.compare_digest(code, provided):
                return True
        return False

    async def setup_mfa(self, *, user_id: str) -> dict[str, Any]:
        """Generate and persist a new TOTP secret for the user.

        Returns the base32 secret and an otpauth:// URI that can be encoded
        as a QR code for any RFC 6238-compatible authenticator app.
        Calling this again rotates the secret immediately.
        """
        user_uuid = self._parse_uuid(user_id)
        user = await self.user_repository.get_user_by_id(user_uuid)
        if not user:
            raise UserNotFoundError("User not found")

        secret = self.generate_mfa_secret()
        try:
            await self.user_repository.set_mfa_secret(user_uuid, encrypt_field(secret))
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        otp_uri = (
            f"otpauth://totp/OMNI%20SuperApp:{user.email}"
            f"?secret={secret}&issuer=OMNI%20SuperApp"
            f"&algorithm=SHA1&digits=6&period=30"
        )
        logger.info(
            "auth.mfa.setup_complete",
            extra={"extra_fields": {"event": "auth.mfa.setup_complete", "user_id": user_id}},
        )
        return {"mfa_secret": secret, "otp_uri": otp_uri}

    async def verify_admin_mfa(self, *, user_id: str, otp: str) -> bool:
        """Validate a TOTP code for an admin user performing a critical action.

        Raises MFANotConfiguredError if the user has not set up MFA.
        Returns True if valid, False if the code is wrong (caller should raise HTTP 403).
        """
        user_uuid = self._parse_uuid(user_id)
        user = await self.user_repository.get_user_by_id(user_uuid)
        if not user:
            raise UserNotFoundError("User not found")
        if not user.mfa_secret:
            raise MFANotConfiguredError("MFA no configurado para este usuario")

        try:
            plaintext_secret = decrypt_field(user.mfa_secret)
        except ValueError as exc:
            raise MFANotConfiguredError(
                "MFA secret corrompido o cifrado con clave distinta. "
                "Por favor re-configure MFA con POST /api/auth/mfa/setup"
            ) from exc

        valid = self._verify_totp(plaintext_secret, otp)
        if not valid:
            logger.warning(
                "auth.mfa.invalid_otp_attempt",
                extra={
                    "extra_fields": {
                        "event": "auth.mfa.invalid_otp_attempt",
                        "user_id": user_id,
                    }
                },
            )
            return False

        # Anti-replay: reject codes already consumed within the 90-second window.
        if await is_totp_replay(user_id, otp):
            logger.warning(
                "auth.mfa.totp_replay_detected",
                extra={
                    "extra_fields": {
                        "event": "auth.mfa.totp_replay_detected",
                        "user_id": user_id,
                    }
                },
            )
            return False

        await mark_totp_used(user_id, otp)
        return True

    @staticmethod
    def _password_hash_fingerprint(password_hash: str) -> str:
        return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def create_password_reset_token(*, user_id: str, password_hash: str) -> str:
        issued_at = datetime.now(timezone.utc)
        payload = {
            "sub": user_id,
            "type": "password_reset",
            "ph": AuthService._password_hash_fingerprint(password_hash),
            "jti": str(uuid.uuid4()),
            "iss": TOKEN_ISSUER,
            "aud": TOKEN_AUDIENCE,
            "iat": issued_at,
            "exp": issued_at + timedelta(minutes=PASSWORD_RESET_TTL_MINUTES),
        }
        return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

    @staticmethod
    def _send_password_reset_email_sync(*, recipient: str, reset_link: str) -> bool:
        return AuthService._send_email_sync(
            recipient=recipient,
            subject="Restablece tu contraseña en Xuve",
            text_body=(
                "Recibimos una solicitud para restablecer tu contraseña en Xuve.\n\n"
                f"Abre el siguiente enlace (válido por {PASSWORD_RESET_TTL_MINUTES} minutos):\n"
                f"{reset_link}\n\n"
                "Si no solicitaste este cambio, puedes ignorar este correo."
            ),
        )

    async def request_password_reset(self, *, email: str) -> dict[str, str]:
        """Generate a single-use signed reset token and dispatch email if SMTP is configured.

        Always returns a uniform message so account existence is never disclosed.
        """
        normalized_email = email.strip().lower()
        user = await self.user_repository.get_user_by_email(normalized_email)
        if user and user.is_active:
            token = self.create_password_reset_token(
                user_id=str(user.id),
                password_hash=user.password_hash,
            )
            base_url = os.environ.get("FRONTEND_BASE_URL", "https://app.xuve.net").rstrip("/")
            reset_link = f"{base_url}/reset-password?token={token}"
            try:
                import asyncio

                sent = await asyncio.to_thread(
                    self._send_password_reset_email_sync,
                    recipient=normalized_email,
                    reset_link=reset_link,
                )
                logger.info(
                    "auth.password_reset.requested",
                    extra={
                        "extra_fields": {
                            "event": "auth.password_reset.requested",
                            "user_id": str(user.id),
                            "email_dispatched": sent,
                        }
                    },
                )
            except Exception as exc:
                logger.warning(
                    "auth.password_reset.email_failed",
                    extra={
                        "extra_fields": {
                            "event": "auth.password_reset.email_failed",
                            "user_id": str(user.id),
                            "error": str(exc),
                        }
                    },
                )
        return {"message": "Si el email existe, se envió un enlace de recuperación."}

    async def reset_password(self, *, token: str, new_password: str) -> dict[str, str]:
        """Validate a single-use password reset token, update password, and revoke sessions."""
        payload = self._decode_token(token.strip(), verify_exp=True)
        if payload.get("type") != "password_reset":
            raise AuthenticationError("Token de recuperación inválido")

        user_uuid = self._parse_uuid(payload.get("sub"))
        user = await self.user_repository.get_user_by_id(user_uuid)
        if not user or not user.is_active:
            raise AuthenticationError("Token de recuperación inválido")

        expected_fp = self._password_hash_fingerprint(user.password_hash)
        provided_fp = str(payload.get("ph") or "")
        if not _hmac.compare_digest(expected_fp, provided_fp):
            raise AuthenticationError("Token de recuperación inválido o ya utilizado")

        user.password_hash = self.hash_password(new_password)
        now = datetime.now(timezone.utc)
        await self.user_repository.revoke_all_user_sessions(
            user_id=user.id,
            revoked_at=now,
        )
        await self.session.commit()
        logger.info(
            "auth.password_reset.completed",
            extra={
                "extra_fields": {
                    "event": "auth.password_reset.completed",
                    "user_id": str(user.id),
                }
            },
        )
        return {"message": "Contraseña actualizada correctamente"}

    @staticmethod
    def _to_canonical_role(role_name: str) -> str:
        return normalize_role_to_canonical_role(
            role_name,
            logger=logger,
            context="auth.role_input",
        )
