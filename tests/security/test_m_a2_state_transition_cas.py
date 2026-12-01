"""M-A2 regression: ``update_service_status`` must compile to an atomic
``UPDATE Service WHERE status IN (...)`` that filters on the legal source
states for each target. We inspect the source to confirm both the
transition map and the bulk UPDATE are present.
"""
from __future__ import annotations

import inspect

from infrastructure.repositories import mobility_repository as repo_mod


def test_valid_prior_states_map_present():
    assert hasattr(repo_mod, "_VALID_PRIOR_STATES")
    mapping = repo_mod._VALID_PRIOR_STATES
    # Spot-check a few transitions called out in the audit
    assert "pending_release" in mapping["finalizado"]
    assert "en_curso" in mapping["pending_release"]
    # No path goes from solicitado straight to finalizado
    assert "solicitado" not in mapping["finalizado"]


def test_update_service_status_uses_atomic_cas():
    src = inspect.getsource(repo_mod.MobilityRepository.update_service_status)
    assert "update(Service)" in src, "Must use SQLAlchemy bulk update()"
    assert "Service.status.in_(list(valid_from))" in src, (
        "Must filter by Service.status.in_(valid_from) — DB-level CAS"
    )
    assert ".returning(Service.id)" in src, "Must use RETURNING to detect lost races"
    assert "raise IllegalServiceTransitionError" in src, (
        "Must raise IllegalServiceTransitionError when CAS fails"
    )


def test_illegal_transition_error_class_exists():
    assert hasattr(repo_mod, "IllegalServiceTransitionError")
    assert issubclass(repo_mod.IllegalServiceTransitionError, Exception)
