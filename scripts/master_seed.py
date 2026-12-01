from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import select, text

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from application.services.auth_service import AuthService
from infrastructure.database import AsyncSessionLocal
from infrastructure.models.identity import Role, User, UserRole

ROLE_SEEDS: list[tuple[str, str]] = [
    ("admin", "Administrador general de plataforma"),
    ("admin_ops", "Administrador de operaciones"),
    ("admin_kyc", "Administrador de validaciones KYC"),
    ("cliente", "Rol base de cliente"),
    ("conductor", "Rol operativo de movilidad"),
    ("repartidor", "Rol operativo de delivery"),
    ("comercio", "Rol operativo de tiendas/comercios"),
    ("user", "Compatibilidad legacy de cliente"),
    ("socio_conductor", "Compatibilidad legacy de conductor"),
    ("socio_repartidor", "Compatibilidad legacy de repartidor"),
    ("socio_comercial", "Compatibilidad legacy de comercio"),
    ("rent_owner", "Propietario Rent-a-Car"),
    ("carga_pesada", "Operador de carga pesada"),
    ("line_admin", "Administrador de línea interurbana"),
    ("chofer_linea", "Chofer de línea interurbana"),
    ("medico", "Profesional médico"),
]

TRUJILLO_SERVICE_ZONES: list[dict[str, str]] = [
    {"name": "Valera", "state": "Trujillo"},
    {"name": "Trujillo Capital", "state": "Trujillo"},
    {"name": "Boconó", "state": "Trujillo"},
    {"name": "Pampanito", "state": "Trujillo"},
]


async def seed_roles() -> dict[str, Role]:
    roles_by_name: dict[str, Role] = {}
    async with AsyncSessionLocal() as session:
        created = 0
        updated = 0
        for role_name, role_description in ROLE_SEEDS:
            result = await session.execute(select(Role).where(Role.name == role_name))
            role = result.scalar_one_or_none()
            if role is None:
                role = Role(name=role_name, description=role_description)
                session.add(role)
                created += 1
            else:
                role.description = role_description
                updated += 1
            roles_by_name[role_name] = role

        await session.commit()

    async with AsyncSessionLocal() as session:
        for role_name, _ in ROLE_SEEDS:
            result = await session.execute(select(Role).where(Role.name == role_name))
            role = result.scalar_one()
            roles_by_name[role_name] = role

    print(f"roles_created={created}")
    print(f"roles_updated={updated}")
    return roles_by_name


async def seed_admin_user(roles_by_name: dict[str, Role]) -> None:
    admin_email = os.getenv("MASTER_SEED_ADMIN_EMAIL", "admin@omni.local").strip().lower()
    admin_password = os.getenv("MASTER_SEED_ADMIN_PASSWORD")
    if not admin_password:
        raise ValueError("FATAL: La variable de entorno MASTER_SEED_ADMIN_PASSWORD es obligatoria para el seed de admin. No se permiten contraseñas por defecto quemadas en el código.")
    admin_name = os.getenv("MASTER_SEED_ADMIN_NAME", "Administrador OMNI")
    admin_phone = os.getenv("MASTER_SEED_ADMIN_PHONE", "+580000000000")
    reset_password = (
        os.getenv("MASTER_SEED_RESET_ADMIN_PASSWORD", "false").strip().lower() == "true"
    )

    async with AsyncSessionLocal() as session:
        user_result = await session.execute(select(User).where(User.email == admin_email))
        admin_user = user_result.scalar_one_or_none()

        if admin_user is None:
            admin_user = User(
                email=admin_email,
                full_name=admin_name,
                phone=admin_phone,
                password_hash=AuthService.hash_password(admin_password),
                is_active=True,
            )
            session.add(admin_user)
            await session.flush()
            print(f"admin_user_created={admin_email}")
        else:
            admin_user.full_name = admin_name
            admin_user.phone = admin_phone
            admin_user.is_active = True
            if reset_password:
                admin_user.password_hash = AuthService.hash_password(admin_password)
            print(f"admin_user_updated={admin_email}")

        for role_name in ("admin", "admin_ops", "admin_kyc"):
            role = roles_by_name.get(role_name)
            if role is None:
                continue
            ur_result = await session.execute(
                select(UserRole).where(
                    UserRole.user_id == admin_user.id,
                    UserRole.role_id == role.id,
                )
            )
            if ur_result.scalar_one_or_none() is None:
                session.add(UserRole(user_id=admin_user.id, role_id=role.id))
                print(f"admin_role_assigned={role_name}")

        await session.commit()


async def seed_trujillo_config_if_supported() -> None:
    async with AsyncSessionLocal() as session:
        table_check = await session.execute(
            text(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                """
            )
        )
        table_names = {row[0] for row in table_check.fetchall()}

        if "service_zones" in table_names:
            inserted = 0
            for zone in TRUJILLO_SERVICE_ZONES:
                exists = await session.execute(
                    text("SELECT 1 FROM service_zones WHERE name = :name LIMIT 1"),
                    {"name": zone["name"]},
                )
                if exists.first() is None:
                    await session.execute(
                        text(
                            """
                            INSERT INTO service_zones (name, state, is_active)
                            VALUES (:name, :state, true)
                            """
                        ),
                        zone,
                    )
                    inserted += 1
            await session.commit()
            print(f"trujillo_service_zones_inserted={inserted}")
            return

        print("trujillo_service_zones_skipped=no_supported_table_found")


async def main() -> None:
    print("master_seed_start=true")
    roles = await seed_roles()
    await seed_admin_user(roles)
    await seed_trujillo_config_if_supported()
    print("master_seed_done=true")


if __name__ == "__main__":
    asyncio.run(main())
