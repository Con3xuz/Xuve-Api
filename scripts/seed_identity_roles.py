import asyncio
from pathlib import Path
import sys

from dotenv import load_dotenv
from sqlalchemy import select
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from infrastructure.database import AsyncSessionLocal
from infrastructure.models.identity import Role

BASE_ROLES: list[tuple[str, str]] = [
    ("cliente", "Rol base para usuarios finales (legacy: user)"),
    ("conductor", "Rol operativo para movilidad"),
    ("repartidor", "Rol operativo para delivery"),
    ("comercio", "Rol operativo para tiendas/comercios"),
    ("admin_ops", "Administrador operativo"),
    ("admin_kyc", "Administrador de validaciones KYC"),
    ("admin", "Administrador general (compatibilidad legacy)"),
]


async def seed_roles() -> None:
    async with AsyncSessionLocal() as session:
        created = 0
        updated = 0
        for role_name, role_description in BASE_ROLES:
            result = await session.execute(select(Role).where(Role.name == role_name))
            role = result.scalar_one_or_none()
            if role is None:
                session.add(Role(name=role_name, description=role_description))
                created += 1
            else:
                role.description = role_description
                updated += 1

        await session.commit()
        print(f"roles_created={created}")
        print(f"roles_updated={updated}")

        verify = await session.execute(select(Role.name).order_by(Role.name.asc()))
        role_names = [name for (name,) in verify.all()]
        print("roles_current=" + ",".join(role_names))


if __name__ == "__main__":
    asyncio.run(seed_roles())
