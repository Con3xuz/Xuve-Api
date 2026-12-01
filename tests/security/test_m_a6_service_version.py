"""M-A6 regression: ``Service`` carries a ``version`` column that SQLAlchemy
treats as the optimistic-locking discriminator (``version_id_col``). The
manual CAS in ``update_service_status`` also bumps it explicitly to keep
the invariant in raw bulk UPDATEs.
"""
from __future__ import annotations

import inspect

from infrastructure.models.mobility import Service
from infrastructure.repositories import mobility_repository as repo_mod


def test_service_table_has_version_column():
    assert "version" in Service.__table__.columns
    col = Service.__table__.columns["version"]
    assert col.nullable is False
    assert "1" in str(col.server_default.arg), (
        "Default version must be 1 so existing rows pass mapper validation"
    )


def test_service_mapper_sets_version_id_col():
    mapper_args = getattr(Service, "__mapper_args__", {})
    assert "version_id_col" in mapper_args, (
        "Service.__mapper_args__ must declare version_id_col for optimistic locking"
    )
    # SQLAlchemy mapper resolves the descriptor to the actual column object
    # at class instantiation; the column name on Service.__table__ is the
    # canonical check that survives different SA versions.
    declared = mapper_args["version_id_col"]
    column_name = getattr(declared, "name", None) or getattr(
        getattr(declared, "column", None), "name", None
    )
    if column_name is None:
        # Fall back to comparing object identity with the table's column.
        assert declared is Service.__table__.columns["version"], (
            "version_id_col must reference the version column on Service"
        )
    else:
        assert column_name == "version"


def test_update_service_status_bumps_version():
    src = inspect.getsource(repo_mod.MobilityRepository.update_service_status)
    assert 'setters["version"] = Service.version + 1' in src, (
        "Bulk UPDATE must include version = version + 1 (M-A6)"
    )
