"""PII-A5 regression: helpers for address/coordinate discretization."""
from __future__ import annotations

from utils.address_privacy import (
    DEFAULT_COORD_DECIMALS,
    PUBLIC_COORD_DECIMALS,
    discretize_address,
    public_geohash,
    truncate_coordinate,
)


def test_truncate_coordinate_keeps_sign_and_precision():
    assert truncate_coordinate(10.4567891234, 4) == 10.4567
    assert truncate_coordinate(-66.987654321, 2) == -66.98
    assert truncate_coordinate(None) is None


def test_default_decimals_are_audit_aligned():
    # 4 dp ≈ 11 m, 2 dp ≈ 1.1 km — both must remain stable so that audit
    # references and frontend assumptions don't drift silently.
    assert DEFAULT_COORD_DECIMALS == 4
    assert PUBLIC_COORD_DECIMALS == 2


def test_discretize_address_returns_last_segment():
    assert (
        discretize_address("Av. Libertador, Edif. ABC, Apto 4-B, Caracas")
        == "Caracas"
    )
    assert discretize_address(None) is None
    assert discretize_address("   ") is None


def test_public_geohash_is_truncated_string():
    assert public_geohash(10.4895, -66.8794) == "10.48,-66.87"
    assert public_geohash(None, -66.0) is None
