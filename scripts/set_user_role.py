"""
Cambia el rol de un usuario por su email.

Uso:
    python scripts/set_user_role.py <email> <rol>

Roles disponibles:
    cliente | conductor | repartidor | comercio | medico
    admin   | admin_ops | admin_kyc  | rent_owner

Ejemplo:
    python scripts/set_user_role.py andres@email.com admin_ops
"""

import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import select

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from infrastructure.database import AsyncSessionLocal
from infrastructure.models.identity import Role, User, UserRole

VALID_ROLES = {
    "cliente", "conductor", "repartidor", "comercio", "medico",
    "admin", "admin_ops", "admin_kyc", "rent_owner",
}


async def set_role(email: str, role_name: str) -> None:
    if role_name not in VALID_ROLES:
        print(f"ERROR: Rol '{role_name}' no válido.")
        print(f"Roles disponibles: {', '.join(sorted(VALID_ROLES))}")
        sys.exit(1)

    async with AsyncSessionLocal() as session:
        # Buscar usuario
        result = await session.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()
        if not user:
            print(f"ERROR: No se encontró usuario con email '{email}'")
            sys.exit(1)

        # Buscar rol destino
        result = await session.execute(select(Role).where(Role.name == role_name))
        role = result.scalar_one_or_none()
        if not role:
            print(f"ERROR: Rol '{role_name}' no existe en la DB. Ejecuta primero: python scripts/seed_identity_roles.py")
            sys.exit(1)

        # Eliminar roles actuales del usuario
        result = await session.execute(
            select(UserRole).where(UserRole.user_id == user.id)
        )
        current_roles = result.scalars().all()
        old_names = []
        for ur in current_roles:
            old_result = await session.execute(select(Role).where(Role.id == ur.role_id))
            old_role = old_result.scalar_one_or_none()
            old_names.append(old_role.name if old_role else str(ur.role_id))
            await session.delete(ur)

        # Asignar nuevo rol
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()

        print(f"OK usuario='{user.full_name or email}' ({email})")
        print(f"   rol anterior : {', '.join(old_names) or 'ninguno'}")
        print(f"   rol nuevo    : {role_name}")
        print()
        print("Cierra sesión en la app y vuelve a iniciar para que el nuevo token refleje el cambio.")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)

    email_arg = sys.argv[1].strip().lower()
    role_arg  = sys.argv[2].strip().lower()
    asyncio.run(set_role(email_arg, role_arg))
