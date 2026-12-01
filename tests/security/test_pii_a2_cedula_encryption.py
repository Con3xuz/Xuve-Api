"""PII-A2 regression: the User model must never persist a cedula in cleartext.

We assert:
  * The legacy ``cedula`` column is gone from the SQLAlchemy table definition.
  * Setting ``user.cedula`` populates ``cedula_encrypted`` with a value that
    differs from plaintext, while ``cedula_last4`` exposes only the last 4
    digits for indexing/masking.
  * Reading ``user.cedula`` returns the original plaintext via decryption.
"""
from __future__ import annotations

from infrastructure.models.identity import User


def test_legacy_plaintext_cedula_column_is_removed():
    table_columns = {c.name for c in User.__table__.columns}
    assert "cedula" not in table_columns, (
        "Legacy plaintext `cedula` column must be removed from the users table"
    )
    assert "cedula_encrypted" in table_columns
    assert "cedula_last4" in table_columns


def test_cedula_setter_encrypts_and_extracts_last4():
    user = User()
    user.cedula = "V-12345678"

    assert user.cedula_encrypted is not None
    assert user.cedula_encrypted != "V-12345678", "cedula must not be stored in plaintext"
    assert "12345678" not in user.cedula_encrypted, (
        "encrypted blob must not contain the plaintext digits"
    )
    assert user.cedula_last4 == "5678"
    # Round-trip through the hybrid_property getter
    assert user.cedula == "V-12345678"


def test_cedula_setter_clears_on_none():
    user = User()
    user.cedula = "V-12345678"
    user.cedula = None
    assert user.cedula_encrypted is None
    assert user.cedula_last4 is None
    assert user.cedula is None
