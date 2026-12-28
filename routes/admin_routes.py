"""
Admin Routes - Panel de Administración integral para Xuve SuperApp.

Centraliza lectura de métricas, validación de vehículos de conductores (placa + foto),
gestión de usuarios, viajes, disputas, finanzas (recargas/retiros), comercios, KYC y auditoría.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from infrastructure.database import get_async_session
from infrastructure.models.audit_log import AuditLog
from infrastructure.models.identity import DriverProfile, Role, User, UserRole
from infrastructure.models.kyc import KYCRequest
from infrastructure.models.market import Order, Store
from infrastructure.models.mobility import ProviderAvailability, Service, ServiceDispute
from infrastructure.models.trust import Dispute
from infrastructure.models.wallet import (
    Wallet,
    WalletRechargeRequest,
    WalletWithdrawalRequest,
)
from infrastructure.repositories.audit_log_repository import AuditLogRepository
from infrastructure.repositories.user_repository import UserRepository
from utils.auth import get_current_user, require_admin_access

router = APIRouter(prefix="/admin", tags=["Admin Panel"])


def _require_admin(user: dict = Depends(get_current_user)) -> dict:
    require_admin_access(user)
    return user


def _parse_uuid(raw: str, label: str = "ID") -> uuid.UUID:
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"{label} inválido") from exc


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


@router.get("/overview")
async def admin_overview(
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    """Métricas generales en tiempo real para el dashboard del panel admin."""
    total_users = (await session.execute(select(func.count()).select_from(User))).scalar_one() or 0
    banned_users = (
        await session.execute(select(func.count()).select_from(User).where(User.is_banned.is_(True)))
    ).scalar_one() or 0

    total_vehicles = (
        await session.execute(select(func.count()).select_from(DriverProfile))
    ).scalar_one() or 0
    pending_vehicles = (
        await session.execute(
            select(func.count())
            .select_from(DriverProfile)
            .where(DriverProfile.verification_status == "pending")
        )
    ).scalar_one() or 0
    approved_vehicles = (
        await session.execute(
            select(func.count())
            .select_from(DriverProfile)
            .where(DriverProfile.is_verified.is_(True))
        )
    ).scalar_one() or 0

    online_drivers = (
        await session.execute(
            select(func.count())
            .select_from(ProviderAvailability)
            .where(ProviderAvailability.status == "online")
        )
    ).scalar_one() or 0

    active_service_statuses = ("solicitado", "asignado", "conductor_llego", "en_curso", "pending_release")
    active_services = (
        await session.execute(
            select(func.count())
            .select_from(Service)
            .where(Service.status.in_(active_service_statuses))
        )
    ).scalar_one() or 0
    completed_services = (
        await session.execute(
            select(func.count()).select_from(Service).where(Service.status == "finalizado")
        )
    ).scalar_one() or 0

    open_service_disputes = (
        await session.execute(
            select(func.count())
            .select_from(ServiceDispute)
            .where(ServiceDispute.status.in_(("abierta", "en_revision")))
        )
    ).scalar_one() or 0
    open_order_disputes = (
        await session.execute(
            select(func.count())
            .select_from(Dispute)
            .where(Dispute.status.in_(("abierta", "en_revision")))
        )
    ).scalar_one() or 0

    pending_recharges = (
        await session.execute(
            select(func.count())
            .select_from(WalletRechargeRequest)
            .where(WalletRechargeRequest.status == "pendiente")
        )
    ).scalar_one() or 0
    pending_withdrawals = (
        await session.execute(
            select(func.count())
            .select_from(WalletWithdrawalRequest)
            .where(WalletWithdrawalRequest.status.in_(("pendiente", "aprobado")))
        )
    ).scalar_one() or 0

    total_stores = (await session.execute(select(func.count()).select_from(Store))).scalar_one() or 0
    pending_kyc = (
        await session.execute(
            select(func.count())
            .select_from(KYCRequest)
            .where(KYCRequest.status.in_(("pendiente", "en_revision")))
        )
    ).scalar_one() or 0

    return {
        "kpis": {
            "total_users": total_users,
            "banned_users": banned_users,
            "total_vehicles": total_vehicles,
            "pending_vehicles": pending_vehicles,
            "approved_vehicles": approved_vehicles,
            "online_drivers": online_drivers,
            "active_services": active_services,
            "completed_services": completed_services,
            "open_disputes": open_service_disputes + open_order_disputes,
            "open_service_disputes": open_service_disputes,
            "open_order_disputes": open_order_disputes,
            "pending_recharges": pending_recharges,
            "pending_withdrawals": pending_withdrawals,
            "total_stores": total_stores,
            "pending_kyc": pending_kyc,
        }
    }


# ─────────────────────── VALIDACIÓN DE VEHÍCULOS ────────────────────────────


@router.get("/vehicles")
async def admin_list_vehicles(
    status: str = Query(default="pending", description="pending | approved | rejected | unsubmitted | all"),
    q: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    """Lista vehículos de conductores para verificación administrativa."""
    stmt = (
        select(DriverProfile, User)
        .join(User, DriverProfile.user_id == User.id)
        .order_by(DriverProfile.updated_at.desc())
        .limit(limit)
    )
    if status and status != "all":
        stmt = stmt.where(DriverProfile.verification_status == status)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                DriverProfile.plate_number.ilike(like),
                User.full_name.ilike(like),
                User.email.ilike(like),
                User.phone.ilike(like),
            )
        )

    rows = (await session.execute(stmt)).all()
    items = []
    for profile, user in rows:
        items.append(
            {
                "driver_profile_id": str(profile.id),
                "user_id": str(user.id),
                "driver_name": user.full_name or "",
                "driver_email": user.email,
                "driver_phone": user.phone,
                "active_role": user.active_role,
                "is_banned": bool(user.is_banned),
                "strikes": int(user.strikes or 0),
                "vehicle_type": profile.vehicle_type,
                "plate_number": profile.plate_number,
                "vehicle_brand": profile.vehicle_brand,
                "vehicle_model": profile.vehicle_model,
                "vehicle_year": profile.vehicle_year,
                "vehicle_color": profile.vehicle_color,
                "vehicle_photo_url": profile.vehicle_photo_url,
                "verification_status": profile.verification_status,
                "verification_rejection_reason": profile.verification_rejection_reason,
                "is_verified": bool(profile.is_verified),
                "verified_at": _iso(profile.verified_at),
                "updated_at": _iso(profile.updated_at),
                "created_at": _iso(profile.created_at),
            }
        )
    return {"vehicles": items, "count": len(items)}


@router.post("/vehicles/{user_id}/approve")
async def admin_approve_vehicle(
    user_id: str,
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    """Aprueba la placa y foto del vehículo de un conductor."""
    target_uuid = _parse_uuid(user_id, "user_id")
    admin_uuid = _parse_uuid(admin["user_id"], "admin_id")

    stmt = select(DriverProfile).where(DriverProfile.user_id == target_uuid)
    profile = (await session.execute(stmt)).scalar_one_or_none()
    if not profile:
        raise HTTPException(status_code=404, detail="Perfil de vehículo no encontrado")
    if not profile.plate_number or not profile.vehicle_photo_url:
        raise HTTPException(
            status_code=400,
            detail="El conductor aún no ha registrado tanto la placa como la foto del vehículo",
        )

    now = datetime.now(timezone.utc)
    profile.is_verified = True
    profile.verification_status = "approved"
    profile.verification_rejection_reason = None
    profile.verified_at = now
    profile.verified_by = admin_uuid

    audit_repo = AuditLogRepository(session)
    await audit_repo.create_log(
        actor_id=admin_uuid,
        action="admin.vehicle.approve",
        target_entity="driver_profile",
        target_id=profile.id,
        details={"user_id": str(target_uuid), "plate_number": profile.plate_number},
    )
    await session.commit()

    return {
        "message": "Vehículo aprobado correctamente",
        "user_id": str(target_uuid),
        "plate_number": profile.plate_number,
        "verification_status": profile.verification_status,
        "is_verified": True,
    }


@router.post("/vehicles/{user_id}/reject")
async def admin_reject_vehicle(
    user_id: str,
    payload: dict[str, Any] = Body(default={}),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    """Rechaza la verificación del vehículo con un motivo y desconecta al conductor si estaba en línea."""
    target_uuid = _parse_uuid(user_id, "user_id")
    admin_uuid = _parse_uuid(admin["user_id"], "admin_id")
    reason = str(payload.get("reason") or "").strip() or "La placa o foto del vehículo no son legibles."

    stmt = select(DriverProfile).where(DriverProfile.user_id == target_uuid)
    profile = (await session.execute(stmt)).scalar_one_or_none()
    if not profile:
        raise HTTPException(status_code=404, detail="Perfil de vehículo no encontrado")

    profile.is_verified = False
    profile.verification_status = "rejected"
    profile.verification_rejection_reason = reason
    profile.verified_at = None
    profile.verified_by = admin_uuid

    # Si estaba online, forzar offline
    avail_stmt = select(ProviderAvailability).where(ProviderAvailability.driver_id == target_uuid)
    avail = (await session.execute(avail_stmt)).scalar_one_or_none()
    if avail and avail.status == "online":
        avail.status = "offline"

    audit_repo = AuditLogRepository(session)
    await audit_repo.create_log(
        actor_id=admin_uuid,
        action="admin.vehicle.reject",
        target_entity="driver_profile",
        target_id=profile.id,
        details={"user_id": str(target_uuid), "plate_number": profile.plate_number, "reason": reason},
    )
    await session.commit()

    return {
        "message": "Vehículo rechazado",
        "user_id": str(target_uuid),
        "verification_status": profile.verification_status,
        "reason": reason,
        "is_verified": False,
    }


# ─────────────────────── GESTIÓN DE USUARIOS ────────────────────────────────


@router.get("/users")
async def admin_list_users(
    q: str = Query(default=""),
    role: str = Query(default=""),
    banned: str = Query(default="all", description="all | true | false"),
    limit: int = Query(default=100, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    stmt = (
        select(User)
        .options(
            selectinload(User.user_roles).selectinload(UserRole.role),
            selectinload(User.driver_profile),
        )
        .order_by(User.created_at.desc())
        .limit(limit)
    )
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                User.full_name.ilike(like),
                User.email.ilike(like),
                User.phone.ilike(like),
            )
        )
    if role.strip():
        stmt = stmt.where(User.active_role == role.strip().lower())
    if banned == "true":
        stmt = stmt.where(User.is_banned.is_(True))
    elif banned == "false":
        stmt = stmt.where(User.is_banned.is_(False))

    users = (await session.execute(stmt)).scalars().all()

    user_ids = [u.id for u in users]
    wallet_map: dict[uuid.UUID, float] = {}
    if user_ids:
        w_rows = (
            await session.execute(
                select(Wallet.user_id, Wallet.balance).where(
                    Wallet.user_id.in_(user_ids),
                    Wallet.wallet_type == "principal",
                )
            )
        ).all()
        for uid, bal in w_rows:
            wallet_map[uid] = float(bal or 0)

    items = []
    for u in users:
        roles = [ur.role.name for ur in (u.user_roles or []) if ur and ur.role]
        dp = u.driver_profile
        items.append(
            {
                "user_id": str(u.id),
                "name": u.full_name or "",
                "email": u.email,
                "phone": u.phone,
                "active_role": u.active_role or (roles[0] if roles else "cliente"),
                "roles": roles,
                "sub_role": u.sub_role,
                "is_active": bool(u.is_active),
                "is_banned": bool(u.is_banned),
                "ban_reason": u.ban_reason,
                "strikes": int(u.strikes or 0),
                "rating_avg": float(u.rating_avg) if u.rating_avg is not None else 5.0,
                "wallet_balance": wallet_map.get(u.id, 0.0),
                "vehicle": (
                    {
                        "plate_number": dp.plate_number,
                        "vehicle_type": dp.vehicle_type,
                        "verification_status": dp.verification_status,
                        "is_verified": bool(dp.is_verified),
                        "vehicle_photo_url": dp.vehicle_photo_url,
                    }
                    if dp
                    else None
                ),
                "created_at": _iso(u.created_at),
            }
        )
    return {"users": items, "count": len(items)}


@router.post("/users/{user_id}/ban")
async def admin_ban_user(
    user_id: str,
    payload: dict[str, Any] = Body(default={}),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    target_uuid = _parse_uuid(user_id, "user_id")
    admin_uuid = _parse_uuid(admin["user_id"], "admin_id")
    if target_uuid == admin_uuid:
        raise HTTPException(status_code=400, detail="No puedes suspender tu propia cuenta")

    reason = str(payload.get("reason") or "").strip() or "Suspendido por administración"
    user_repo = UserRepository(session)
    user = await user_repo.get_user_by_id(target_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    user.is_banned = True
    user.ban_reason = reason
    await user_repo.revoke_all_user_sessions(user_id=target_uuid, revoked_at=datetime.now(timezone.utc))

    avail = (
        await session.execute(
            select(ProviderAvailability).where(ProviderAvailability.driver_id == target_uuid)
        )
    ).scalar_one_or_none()
    if avail:
        avail.status = "offline"

    audit_repo = AuditLogRepository(session)
    await audit_repo.create_log(
        actor_id=admin_uuid,
        action="admin.user.ban",
        target_entity="user",
        target_id=target_uuid,
        details={"reason": reason},
    )
    await session.commit()
    return {"message": "Usuario suspendido", "user_id": str(target_uuid), "is_banned": True}


@router.post("/users/{user_id}/unban")
async def admin_unban_user(
    user_id: str,
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    target_uuid = _parse_uuid(user_id, "user_id")
    admin_uuid = _parse_uuid(admin["user_id"], "admin_id")

    user_repo = UserRepository(session)
    user = await user_repo.get_user_by_id(target_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    user.is_banned = False
    user.ban_reason = None

    audit_repo = AuditLogRepository(session)
    await audit_repo.create_log(
        actor_id=admin_uuid,
        action="admin.user.unban",
        target_entity="user",
        target_id=target_uuid,
        details={},
    )
    await session.commit()
    return {"message": "Usuario reactivado", "user_id": str(target_uuid), "is_banned": False}


@router.post("/users/{user_id}/role")
async def admin_set_user_role(
    user_id: str,
    payload: dict[str, Any] = Body(...),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    target_uuid = _parse_uuid(user_id, "user_id")
    admin_uuid = _parse_uuid(admin["user_id"], "admin_id")
    new_role = str(payload.get("role") or "").strip().lower()
    allowed = {"cliente", "conductor", "repartidor", "comercio", "medico", "rent_owner", "admin", "admin_ops", "admin_kyc"}
    if new_role not in allowed:
        raise HTTPException(status_code=400, detail=f"Rol inválido. Permitidos: {', '.join(sorted(allowed))}")

    user_repo = UserRepository(session)
    user = await user_repo.get_user_by_id(target_uuid)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    role_obj = await user_repo.get_role_by_name(new_role)
    if not role_obj:
        role_obj = await user_repo.create_role(name=new_role, description=f"Rol {new_role}")
    await user_repo.assign_role_to_user(user_id=user.id, role_id=role_obj.id)
    user.active_role = new_role

    audit_repo = AuditLogRepository(session)
    await audit_repo.create_log(
        actor_id=admin_uuid,
        action="admin.user.set_role",
        target_entity="user",
        target_id=target_uuid,
        details={"role": new_role},
    )
    await session.commit()
    return {"message": f"Rol actualizado a {new_role}", "user_id": str(target_uuid), "role": new_role}


# ─────────────────────── VIAJES / SERVICIOS ─────────────────────────────────


@router.get("/services")
async def admin_list_services(
    status: str = Query(default="all"),
    limit: int = Query(default=80, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    stmt = select(Service).order_by(Service.created_at.desc()).limit(limit)
    if status and status != "all":
        stmt = stmt.where(Service.status == status)
    services = (await session.execute(stmt)).scalars().all()

    user_ids = set()
    for s in services:
        if s.client_id:
            user_ids.add(s.client_id)
        if s.assigned_driver_id:
            user_ids.add(s.assigned_driver_id)

    user_map: dict[uuid.UUID, dict[str, Any]] = {}
    if user_ids:
        u_rows = (
            await session.execute(select(User.id, User.full_name, User.email).where(User.id.in_(user_ids)))
        ).all()
        for uid, fname, email in u_rows:
            user_map[uid] = {"name": fname or email, "email": email}

    items = []
    for s in services:
        items.append(
            {
                "service_id": str(s.id),
                "status": s.status,
                "client": user_map.get(s.client_id, {"name": str(s.client_id)}),
                "assigned_driver": user_map.get(s.assigned_driver_id) if s.assigned_driver_id else None,
                "pickup_address": s.pickup_address or f"{s.origin_lat:.4f}, {s.origin_lon:.4f}",
                "dropoff_address": s.dropoff_address or f"{s.dest_lat:.4f}, {s.dest_lon:.4f}",
                "pickup_reference": s.pickup_reference,
                "fare_estimate": float(s.fare_estimate or 0),
                "fare_final": float(s.fare_final) if s.fare_final is not None else None,
                "requested_at": _iso(s.requested_at),
                "finished_at": _iso(s.finished_at),
                "created_at": _iso(s.created_at),
            }
        )
    return {"services": items, "count": len(items)}


# ─────────────────────── DISPUTAS ───────────────────────────────────────────


@router.get("/disputes")
async def admin_list_disputes(
    status: str = Query(default="all"),
    limit: int = Query(default=80, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    s_stmt = select(ServiceDispute).order_by(ServiceDispute.created_at.desc()).limit(limit)
    o_stmt = select(Dispute).order_by(Dispute.created_at.desc()).limit(limit)
    if status and status != "all":
        s_stmt = s_stmt.where(ServiceDispute.status == status)
        o_stmt = o_stmt.where(Dispute.status == status)

    service_disputes = (await session.execute(s_stmt)).scalars().all()
    order_disputes = (await session.execute(o_stmt)).scalars().all()

    items = []
    for d in service_disputes:
        items.append(
            {
                "dispute_id": str(d.id),
                "kind": "service",
                "target_id": str(d.service_id),
                "dispute_type": d.dispute_type,
                "complainant_id": str(d.complainant_id),
                "accused_id": str(d.accused_id),
                "reason": d.reason,
                "status": d.status,
                "resolution": d.resolution,
                "created_at": _iso(d.created_at),
                "resolved_at": _iso(d.resolved_at),
            }
        )
    for d in order_disputes:
        items.append(
            {
                "dispute_id": str(d.id),
                "kind": "order",
                "target_id": str(d.order_id),
                "dispute_type": "order_dispute",
                "complainant_id": str(d.complainant_id),
                "accused_id": None,
                "reason": d.reason,
                "status": d.status,
                "resolution": d.resolution,
                "created_at": _iso(d.created_at),
                "resolved_at": _iso(d.resolved_at),
            }
        )
    items.sort(key=lambda x: x["created_at"] or "", reverse=True)
    return {"disputes": items, "count": len(items)}


# ─────────────────────── FINANZAS (RECARGAS Y RETIROS) ──────────────────────


@router.get("/wallet/requests")
async def admin_wallet_requests(
    status: str = Query(default="pendiente"),
    limit: int = Query(default=80, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    r_stmt = (
        select(WalletRechargeRequest, User)
        .join(User, WalletRechargeRequest.user_id == User.id)
        .order_by(WalletRechargeRequest.created_at.desc())
        .limit(limit)
    )
    w_stmt = (
        select(WalletWithdrawalRequest, User)
        .join(User, WalletWithdrawalRequest.user_id == User.id)
        .order_by(WalletWithdrawalRequest.created_at.desc())
        .limit(limit)
    )
    if status and status != "all":
        r_stmt = r_stmt.where(WalletRechargeRequest.status == status)
        w_stmt = w_stmt.where(WalletWithdrawalRequest.status == status)

    recharges = [
        {
            "recharge_id": str(req.id),
            "user_id": str(u.id),
            "user_name": u.full_name or u.email,
            "user_email": u.email,
            "status": req.status,
            "amount_usd": float(req.amount_usd or 0),
            "amount_bs": float(req.amount_bs or 0),
            "payment_method": req.payment_method,
            "payment_reference": req.payment_reference,
            "bank_name": req.bank_name,
            "phone": req.phone,
            "rejection_reason": req.rejection_reason,
            "created_at": _iso(req.created_at),
        }
        for req, u in (await session.execute(r_stmt)).all()
    ]

    withdrawals = [
        {
            "withdrawal_id": str(req.id),
            "user_id": str(u.id),
            "user_name": u.full_name or u.email,
            "user_email": u.email,
            "status": req.status,
            "amount_usd": float(req.amount_usd or 0),
            "bank_name": req.bank_name,
            "phone": req.phone,
            "document_id": req.document_id,
            "external_reference": req.external_reference,
            "rejection_reason": req.rejection_reason,
            "created_at": _iso(req.created_at),
        }
        for req, u in (await session.execute(w_stmt)).all()
    ]

    return {"recharges": recharges, "withdrawals": withdrawals}


# ─────────────────────── COMERCIOS ──────────────────────────────────────────


@router.get("/stores")
async def admin_list_stores(
    limit: int = Query(default=100, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    rows = (
        await session.execute(
            select(Store, User)
            .join(User, Store.owner_id == User.id)
            .order_by(Store.created_at.desc())
            .limit(limit)
        )
    ).all()
    stores = [
        {
            "store_id": str(s.id),
            "name": s.name,
            "category": s.category,
            "address": s.address,
            "phone": s.phone,
            "is_active": bool(s.is_active),
            "is_open": bool(s.is_open),
            "rating_avg": float(s.rating_avg) if s.rating_avg is not None else 5.0,
            "owner_name": u.full_name or u.email,
            "owner_email": u.email,
            "created_at": _iso(s.created_at),
        }
        for s, u in rows
    ]
    return {"stores": stores, "count": len(stores)}


@router.patch("/stores/{store_id}/toggle")
async def admin_toggle_store(
    store_id: str,
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    sid = _parse_uuid(store_id, "store_id")
    admin_uuid = _parse_uuid(admin["user_id"], "admin_id")
    store = (await session.execute(select(Store).where(Store.id == sid))).scalar_one_or_none()
    if not store:
        raise HTTPException(status_code=404, detail="Comercio no encontrado")
    store.is_active = not bool(store.is_active)
    audit_repo = AuditLogRepository(session)
    await audit_repo.create_log(
        actor_id=admin_uuid,
        action="admin.store.toggle_active",
        target_entity="store",
        target_id=sid,
        details={"is_active": store.is_active},
    )
    await session.commit()
    return {"message": "Estado de comercio actualizado", "store_id": str(sid), "is_active": store.is_active}


# ─────────────────────── KYC & AUDITORÍA ────────────────────────────────────


@router.get("/kyc")
async def admin_list_kyc(
    status: str = Query(default="all"),
    limit: int = Query(default=80, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    stmt = (
        select(KYCRequest)
        .options(selectinload(KYCRequest.user), selectinload(KYCRequest.documents))
        .order_by(KYCRequest.created_at.desc())
        .limit(limit)
    )
    if status and status != "all":
        stmt = stmt.where(KYCRequest.status == status)
    reqs = (await session.execute(stmt)).scalars().all()
    items = [
        {
            "kyc_id": str(r.id),
            "user_id": str(r.user_id),
            "user_name": r.user.full_name if r.user else "",
            "user_email": r.user.email if r.user else "",
            "status": r.status,
            "notes": r.notes,
            "documents": [
                {
                    "document_id": str(doc.id),
                    "document_type": doc.document_type,
                    "document_url": doc.document_url,
                    "status": doc.status,
                }
                for doc in (r.documents or [])
            ],
            "submitted_at": _iso(r.submitted_at),
            "resolved_at": _iso(r.resolved_at),
        }
        for r in reqs
    ]
    return {"kyc_requests": items, "count": len(items)}


@router.get("/audit-logs")
async def admin_audit_logs(
    limit: int = Query(default=80, ge=1, le=200),
    admin: dict = Depends(_require_admin),
    session: AsyncSession = Depends(get_async_session),
):
    rows = (
        await session.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit))
    ).scalars().all()
    return {
        "logs": [
            {
                "id": str(log.id),
                "actor_id": str(log.actor_id) if log.actor_id else None,
                "action": log.action,
                "target_entity": log.target_entity,
                "target_id": str(log.target_id) if log.target_id else None,
                "details": log.details,
                "result": log.result,
                "created_at": _iso(log.created_at),
            }
            for log in rows
        ]
    }
