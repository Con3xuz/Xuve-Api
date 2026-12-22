import pytest
from pydantic import ValidationError

from application.services.auth_service import AuthService
from models.user_models import ResetPasswordRequest, UserCreate, VerifyEmailRequest


def test_user_create_accepts_8_char_password_and_rejects_7():
    user = UserCreate(
        email="cliente@example.com",
        password="Pass123!",
        name="Cliente Test",
        role="cliente",
    )
    assert user.role == "cliente"

    with pytest.raises(ValidationError):
        UserCreate(
            email="cliente@example.com",
            password="Pas123!",
            name="Cliente Test",
            role="cliente",
        )


def test_reset_password_accepts_8_char_password_and_rejects_7():
    req = ResetPasswordRequest(
        token="valid-reset-token-123456",
        new_password="Pass123!",
    )
    assert req.new_password == "Pass123!"

    with pytest.raises(ValidationError):
        ResetPasswordRequest(
            token="valid-reset-token-123456",
            new_password="Pas123!",
        )


@pytest.mark.parametrize("role", ["cliente", "conductor"])
def test_self_registration_allows_only_cliente_and_conductor(role: str):
    user = UserCreate(
        email=f"{role}@example.com",
        password="Pass123!",
        name="Usuario Test",
        role=role,
    )
    assert user.role == role


@pytest.mark.parametrize("role", ["repartidor", "comercio", "admin", "medico"])
def test_self_registration_rejects_disabled_or_privileged_roles(role: str):
    with pytest.raises(ValidationError):
        UserCreate(
            email=f"{role}@example.com",
            password="Pass123!",
            name="Usuario Test",
            role=role,
        )


def test_email_verification_required_by_default(monkeypatch):
    monkeypatch.delenv("REQUIRE_EMAIL_VERIFICATION", raising=False)
    assert AuthService._is_email_verification_required() is True

    monkeypatch.setenv("REQUIRE_EMAIL_VERIFICATION", "false")
    assert AuthService._is_email_verification_required() is False


def test_email_verification_code_generation_is_deterministic_6_digits():
    user_id = "00000000-0000-0000-0000-000000000123"
    password_hash = "$2b$12$abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH"

    code = AuthService._generate_email_verification_code(
        user_id=user_id,
        password_hash=password_hash,
    )
    same_code = AuthService._generate_email_verification_code(
        user_id=user_id,
        password_hash=password_hash,
    )
    other_code = AuthService._generate_email_verification_code(
        user_id=user_id,
        password_hash="different-hash",
    )

    assert len(code) == 6
    assert code.isdigit()
    assert code == same_code
    assert code != other_code


def test_verify_email_request_validates_6_digits():
    req = VerifyEmailRequest(email="user@example.com", code="123456")
    assert req.code == "123456"

    with pytest.raises(ValidationError):
        VerifyEmailRequest(email="user@example.com", code="12345")

    with pytest.raises(ValidationError):
        VerifyEmailRequest(email="user@example.com", code="abcdef")
