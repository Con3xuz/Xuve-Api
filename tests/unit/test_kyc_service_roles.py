from __future__ import annotations

import pytest

from application.services.kyc_service import KYCRoleAssignmentError, KYCService


def test_normalize_role_accepts_canonical_role_for_new_submission() -> None:
    assert (
        KYCService._normalize_role(
            "  Repartidor  ",
            allow_legacy_alias=False,
        )
        == "repartidor"
    )


def test_normalize_role_rejects_legacy_alias_for_new_submission() -> None:
    with pytest.raises(KYCRoleAssignmentError):
        KYCService._normalize_role(
            "driver",
            allow_legacy_alias=False,
        )


def test_normalize_role_allows_legacy_alias_for_historical_resolution() -> None:
    assert (
        KYCService._normalize_role(
            "driver",
            allow_legacy_alias=True,
        )
        == "conductor"
    )


def test_normalize_role_rejects_disallowed_canonical_role() -> None:
    with pytest.raises(KYCRoleAssignmentError):
        KYCService._normalize_role(
            "admin",
            allow_legacy_alias=False,
        )
