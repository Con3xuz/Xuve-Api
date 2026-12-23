from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from infrastructure.models.identity import (
    DriverProfile,
    Role,
    Session,
    TokenDenylist,
    User,
    UserRole,
)


class UserRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_user_by_email(self, email: str) -> User | None:
        stmt = (
            select(User)
            .where(User.email == email)
            .options(
                selectinload(User.user_roles).selectinload(UserRole.role),
                selectinload(User.driver_profile),
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_by_phone(self, phone: str) -> User | None:
        stmt = (
            select(User)
            .where(User.phone == phone)
            .options(
                selectinload(User.user_roles).selectinload(UserRole.role),
                selectinload(User.driver_profile),
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_by_id(self, user_id: uuid.UUID) -> User | None:
        stmt = (
            select(User)
            .where(User.id == user_id)
            .options(
                selectinload(User.user_roles).selectinload(UserRole.role),
                selectinload(User.driver_profile),
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_user(
        self,
        *,
        email: str,
        password_hash: str,
        full_name: str | None = None,
        phone: str | None = None,
        is_active: bool = True,
        active_role: str | None = None,
        sub_role: str | None = None,
        avatar_url: str | None = None,
    ) -> User:
        user = User(
            email=email,
            password_hash=password_hash,
            full_name=full_name,
            phone=phone,
            is_active=is_active,
            active_role=active_role,
            sub_role=sub_role,
            avatar_url=avatar_url,
        )
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def update_user_profile(
        self,
        user: User,
        *,
        full_name: str | None = None,
        phone: str | None = None,
        avatar_url: str | None = None,
    ) -> User:
        if full_name is not None:
            user.full_name = full_name
        if phone is not None:
            user.phone = phone
        if avatar_url is not None:
            user.avatar_url = avatar_url
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def upsert_driver_profile(
        self,
        *,
        user_id: uuid.UUID,
        vehicle_type: str | None = None,
        plate_number: str | None = None,
        vehicle_brand: str | None = None,
        vehicle_model: str | None = None,
        vehicle_year: int | None = None,
        vehicle_color: str | None = None,
        license_category: str | None = None,
        vehicle_photo_url: str | None = None,
        submit_for_verification: bool = False,
    ) -> DriverProfile:
        stmt = select(DriverProfile).where(DriverProfile.user_id == user_id)
        res = await self.session.execute(stmt)
        profile = res.scalar_one_or_none()
        normalized_plate = plate_number.strip().upper() if isinstance(plate_number, str) and plate_number.strip() else None
        normalized_photo = vehicle_photo_url.strip() if isinstance(vehicle_photo_url, str) and vehicle_photo_url.strip() else None

        if not profile:
            profile = DriverProfile(
                user_id=user_id,
                vehicle_type=vehicle_type or "mototaxi",
                plate_number=normalized_plate,
                vehicle_brand=vehicle_brand,
                vehicle_model=vehicle_model,
                vehicle_year=vehicle_year,
                vehicle_color=vehicle_color,
                license_category=license_category,
                vehicle_photo_url=normalized_photo,
                verification_status="pending" if (submit_for_verification or (normalized_plate and normalized_photo)) else "unsubmitted",
                is_verified=False,
            )
            self.session.add(profile)
        else:
            plate_or_photo_changed = False
            if vehicle_type is not None:
                profile.vehicle_type = vehicle_type
            if normalized_plate is not None:
                if normalized_plate != profile.plate_number:
                    plate_or_photo_changed = True
                profile.plate_number = normalized_plate
            if vehicle_brand is not None:
                profile.vehicle_brand = vehicle_brand
            if vehicle_model is not None:
                profile.vehicle_model = vehicle_model
            if vehicle_year is not None:
                profile.vehicle_year = vehicle_year
            if vehicle_color is not None:
                profile.vehicle_color = vehicle_color
            if license_category is not None:
                profile.license_category = license_category
            if normalized_photo is not None:
                if normalized_photo != profile.vehicle_photo_url:
                    plate_or_photo_changed = True
                profile.vehicle_photo_url = normalized_photo

            if (submit_for_verification or plate_or_photo_changed) and profile.plate_number and profile.vehicle_photo_url:
                profile.verification_status = "pending"
                profile.is_verified = False
                profile.verification_rejection_reason = None
                profile.verified_at = None
                profile.verified_by = None
        await self.session.flush()
        await self.session.refresh(profile)
        return profile

    async def get_role_by_name(self, name: str) -> Role | None:
        result = await self.session.execute(select(Role).where(Role.name == name))
        return result.scalar_one_or_none()

    async def create_role(self, name: str, description: str | None = None) -> Role:
        role = Role(name=name, description=description)
        self.session.add(role)
        await self.session.flush()
        await self.session.refresh(role)
        return role

    async def assign_role(self, user_id: uuid.UUID, role_id: uuid.UUID) -> UserRole:
        existing_stmt = select(UserRole).where(
            UserRole.user_id == user_id,
            UserRole.role_id == role_id,
        )
        existing_result = await self.session.execute(existing_stmt)
        existing = existing_result.scalar_one_or_none()
        if existing:
            return existing

        user_role = UserRole(user_id=user_id, role_id=role_id)
        self.session.add(user_role)
        await self.session.flush()
        await self.session.refresh(user_role)
        return user_role

    async def list_user_role_names(self, user: User) -> list[str]:
        if "user_roles" in inspect(user).unloaded:
            stmt = (
                select(Role.name)
                .join(UserRole, UserRole.role_id == Role.id)
                .where(UserRole.user_id == user.id)
            )
            result = await self.session.execute(stmt)
            return list(result.scalars().all())
        if user.user_roles is None:
            return []
        return [user_role.role.name for user_role in user.user_roles if user_role.role]

    async def get_session_by_token(
        self,
        session_token: str,
        *,
        for_update: bool = False,
    ) -> Session | None:
        stmt = select(Session).where(Session.session_token == session_token).options(
            selectinload(Session.user)
            .selectinload(User.user_roles)
            .selectinload(UserRole.role),
            selectinload(Session.user).selectinload(User.driver_profile),
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_session(
        self,
        *,
        user_id: uuid.UUID,
        session_token: str,
        expires_at: datetime,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> Session:
        # PII-A6: nunca persistir la IP en texto plano. Se almacena un hash
        # HMAC-SHA256 truncado para correlación operativa (rate-limit, abuso)
        # sin exponer geolocalización histórica si la DB se filtra.
        from utils.pii_hash import hash_ip  # local import — evita ciclo
        session = Session(
            user_id=user_id,
            session_token=session_token,
            expires_at=expires_at,
            user_agent=user_agent,
            ip_address=hash_ip(ip_address),
        )
        self.session.add(session)
        await self.session.flush()
        await self.session.refresh(session)
        return session

    async def revoke_session_by_token(
        self,
        *,
        session_token: str,
        revoked_at: datetime,
    ) -> Session | None:
        session = await self.get_session_by_token(session_token)
        if not session:
            return None
        session.revoked_at = revoked_at
        await self.session.flush()
        await self.session.refresh(session)
        return session

    async def revoke_session(
        self,
        *,
        session: Session,
        revoked_at: datetime,
    ) -> Session:
        session.revoked_at = revoked_at
        await self.session.flush()
        await self.session.refresh(session)
        return session

    async def denylist_token_jti(
        self,
        *,
        jti: str,
        token_type: str,
        expires_at: datetime,
        reason: str | None = None,
        revoked_at: datetime,
    ) -> TokenDenylist:
        existing_stmt = select(TokenDenylist).where(TokenDenylist.jti == jti)
        existing_result = await self.session.execute(existing_stmt)
        existing = existing_result.scalar_one_or_none()
        if existing:
            return existing

        denylist_entry = TokenDenylist(
            jti=jti,
            token_type=token_type,
            reason=reason,
            expires_at=expires_at,
            revoked_at=revoked_at,
        )
        self.session.add(denylist_entry)
        await self.session.flush()
        await self.session.refresh(denylist_entry)
        return denylist_entry

    async def is_token_jti_denylisted(
        self,
        *,
        jti: str,
        token_type: str,
        at_time: datetime | None = None,
    ) -> bool:
        now = at_time or datetime.now(timezone.utc)
        stmt = (
            select(TokenDenylist.id)
            .where(TokenDenylist.jti == jti)
            .where(TokenDenylist.token_type == token_type)
            .where(TokenDenylist.expires_at >= now)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def set_mfa_secret(self, user_id: uuid.UUID, secret: str | None) -> None:
        """Store or clear the TOTP secret for the given user."""
        user = await self.get_user_by_id(user_id)
        if user:
            user.mfa_secret = secret
            await self.session.flush()

    async def revoke_all_user_sessions(
        self,
        *,
        user_id: uuid.UUID,
        revoked_at: datetime,
    ) -> int:
        """Revoke all active refresh sessions for a user (e.g. after password reset)."""
        stmt = (
            update(Session)
            .where(Session.user_id == user_id)
            .where(Session.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return int(result.rowcount or 0)
