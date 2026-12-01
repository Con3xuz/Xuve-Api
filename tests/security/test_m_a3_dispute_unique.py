"""M-A3 regression: a duplicate ServiceDispute must be impossible.

Guard 1: the table has a UNIQUE constraint on ``service_id``.
Guard 2: ``create_service_dispute`` translates IntegrityError → semantic
DuplicateServiceDisputeError so the route layer can return HTTP 409.
Guard 3: ``mobility_service`` calls the lookup with ``for_update=True``
to serialize concurrent open-dispute attempts.
"""
from __future__ import annotations

import inspect

from infrastructure.models.mobility import ServiceDispute
from infrastructure.repositories import mobility_repository as repo_mod
from application.services import mobility_service as svc_mod


def test_service_disputes_has_unique_service_id():
    constraints = ServiceDispute.__table__.constraints
    unique_constraints = [
        c for c in constraints if type(c).__name__ == "UniqueConstraint"
    ]
    columns_per_uc = [
        tuple(col.name for col in uc.columns) for uc in unique_constraints
    ]
    assert ("service_id",) in columns_per_uc, (
        "service_disputes must have UNIQUE(service_id) to prevent duplicates"
    )


def test_repository_translates_integrity_error_to_semantic_exception():
    assert hasattr(repo_mod, "DuplicateServiceDisputeError")
    src = inspect.getsource(repo_mod.MobilityRepository.create_service_dispute)
    assert "IntegrityError" in src
    assert "DuplicateServiceDisputeError" in src


def test_service_layer_locks_dispute_lookup():
    src_driver = inspect.getsource(svc_mod.MobilityService.driver_open_payment_dispute)
    assert "get_service_dispute_by_service_id" in src_driver
    assert "for_update=True" in src_driver, (
        "driver_open_payment_dispute must lock the lookup with for_update=True"
    )
    src_client = inspect.getsource(
        svc_mod.MobilityService.client_open_false_completion_dispute
    )
    assert "for_update=True" in src_client, (
        "client_open_false_completion_dispute must lock the lookup with for_update=True"
    )
