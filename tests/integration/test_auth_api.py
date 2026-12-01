from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import jwt
import pytest
from application.services.auth_service import DuplicateEmailError, InvalidCredentialsError

pytestmark = pytest.mark.asyncio


def _build_jwt(user_id: str, role: str = "cliente") -> str:
    payload = {
        "user_id": user_id,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
    }
    return jwt.encode(
        payload,
        "pytest-auth-secret-key-with-minimum-32-bytes",
        algorithm="HS256",
    )


async def test_register_user_returns_neutral_response_without_token(
    auth_client,
    override_auth_service,
) -> None:
    auth_service = AsyncMock()
    auth_service.register_user.return_value = {
        "user_id": "user_test_001",
        "email": "new.user@example.com",
        "registered": True,
    }
    override_auth_service(auth_service)

    response = await auth_client.post(
        "/api/auth/register",
        json={
            "email": "new.user@example.com",
            "password": "SecurePass#123",
            "name": "New User",
            "phone": "+584121234567",
        },
    )

    assert response.status_code == 202
    payload = response.json()
    assert (
        payload["message"]
        == "Si los datos son correctos, recibirás un correo de confirmación."
    )
    assert "token" not in payload
    assert "user" not in payload
    auth_service.register_user.assert_awaited_once()

async def test_register_duplicate_email_returns_same_neutral_response(
    auth_client,
    override_auth_service,
) -> None:
    auth_service = AsyncMock()
    auth_service.register_user.side_effect = DuplicateEmailError("Email already registered")
    override_auth_service(auth_service)

    response = await auth_client.post(
        "/api/auth/register",
        json={
            "email": "existing.user@example.com",
            "password": "SecurePass#123",
            "name": "Existing User",
            "phone": "+584121234567",
        },
    )

    assert response.status_code == 202
    payload = response.json()
    assert (
        payload["message"]
        == "Si los datos son correctos, recibirás un correo de confirmación."
    )
    assert "token" not in payload
    assert "user" not in payload


async def test_login_success_returns_jwt_and_sets_session_cookie(
    auth_client,
    override_auth_service,
) -> None:
    token = _build_jwt("user_test_002")
    refresh_token = "refresh_token_test_002"
    auth_service = AsyncMock()
    auth_service.login_user.return_value = (
        {
            "user_id": "user_test_002",
            "email": "login.user@example.com",
            "name": "Login User",
            "role": "cliente",
        },
        token,
        refresh_token,
    )
    override_auth_service(auth_service)

    response = await auth_client.post(
        "/api/auth/login",
        json={
            "email": "login.user@example.com",
            "password": "securePass123",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["token"] == token
    assert payload["refresh_token"] == refresh_token
    assert payload["token"].count(".") == 2
    set_cookie = response.headers.get("set-cookie", "")
    assert "access_token=" in set_cookie
    assert "refresh_token=" in set_cookie
    auth_service.login_user.assert_awaited_once()


async def test_login_failure_returns_http_401(
    auth_client,
    override_auth_service,
) -> None:
    auth_service = AsyncMock()
    auth_service.login_user.side_effect = InvalidCredentialsError("Invalid credentials")
    override_auth_service(auth_service)

    response = await auth_client.post(
        "/api/auth/login",
        json={
            "email": "login.user@example.com",
            "password": "wrong-password",
        },
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Email o contraseña incorrectos"


async def test_refresh_success_rotates_access_and_refresh_tokens(
    auth_client,
    override_auth_service,
) -> None:
    access_token = _build_jwt("user_test_003")
    rotated_refresh_token = "refresh_token_rotated_003"
    auth_service = AsyncMock()
    auth_service.refresh_session.return_value = (
        {
            "user_id": "user_test_003",
            "email": "refresh.user@example.com",
            "name": "Refresh User",
            "role": "cliente",
        },
        access_token,
        rotated_refresh_token,
    )
    override_auth_service(auth_service)

    response = await auth_client.post(
        "/api/auth/refresh",
        headers={"X-Refresh-Token": "refresh_token_old_003"},
        json={},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["token"] == access_token
    assert payload["refresh_token"] == rotated_refresh_token
    set_cookie = response.headers.get("set-cookie", "")
    assert "access_token=" in set_cookie
    assert "refresh_token=" in set_cookie
    auth_service.refresh_session.assert_awaited_once()
