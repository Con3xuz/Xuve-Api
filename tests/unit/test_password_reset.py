from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from application.services.auth_service import AuthService, AuthenticationError

pytestmark = pytest.mark.asyncio


def _make_user(password: str = "OldPass2026!") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        email="user@xuve.net",
        password_hash=AuthService.hash_password(password),
        is_active=True,
    )


async def test_request_password_reset_returns_uniform_message_for_unknown_email():
    session = AsyncMock()
    user_repo = AsyncMock()
    user_repo.get_user_by_email.return_value = None

    service = AuthService(session=session, user_repository=user_repo)
    response = await service.request_password_reset(email="missing@xuve.net")

    assert "recuperación" in response["message"].lower()
    user_repo.get_user_by_email.assert_awaited_once_with("missing@xuve.net")


async def test_reset_password_updates_hash_revokes_sessions_and_blocks_reuse():
    user = _make_user("OldPass2026!")
    old_hash = user.password_hash

    session = AsyncMock()
    user_repo = AsyncMock()
    user_repo.get_user_by_id.return_value = user
    user_repo.revoke_all_user_sessions.return_value = 2

    service = AuthService(session=session, user_repository=user_repo)
    token = service.create_password_reset_token(
        user_id=str(user.id),
        password_hash=old_hash,
    )

    result = await service.reset_password(token=token, new_password="NewPass2026!")
    assert "actualizada" in result["message"].lower()
    assert user.password_hash != old_hash
    assert AuthService.verify_password("NewPass2026!", user.password_hash)
    user_repo.revoke_all_user_sessions.assert_awaited_once()
    session.commit.assert_awaited_once()

    # Single-use guarantee: replaying the same token after password change must fail.
    with pytest.raises(AuthenticationError):
        await service.reset_password(token=token, new_password="AnotherPass2026!")


async def test_reset_password_rejects_access_token():
    user = _make_user("OldPass2026!")
    session = AsyncMock()
    user_repo = AsyncMock()
    user_repo.get_user_by_id.return_value = user

    service = AuthService(session=session, user_repository=user_repo)
    access_token = service.create_access_token(user_id=str(user.id), role="cliente")

    with pytest.raises(AuthenticationError):
        await service.reset_password(token=access_token, new_password="NewPass2026!")
