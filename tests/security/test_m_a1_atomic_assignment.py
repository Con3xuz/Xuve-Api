"""M-A1 regression: ``accept_assignment_atomic`` and ``reject_other_assignments``
must compile to a single bulk UPDATE with a status filter (compare-and-swap),
not a read-then-loop. We assert the rendered SQL contains the WHERE filter on
``status='pendiente'`` and uses ``UPDATE`` instead of multiple ``SET`` calls.
"""
from __future__ import annotations

import inspect

from infrastructure.repositories import mobility_repository as repo_mod


def test_accept_assignment_atomic_exists_and_uses_cas():
    func = getattr(repo_mod.MobilityRepository, "accept_assignment_atomic", None)
    assert func is not None, "accept_assignment_atomic must exist (M-A1 fix)"
    src = inspect.getsource(func)
    assert "update(ServiceAssignment)" in src, "Must use SQLAlchemy bulk update()"
    assert "ServiceAssignment.status == \"pendiente\"" in src, (
        "Must filter by status='pendiente' (CAS)"
    )
    assert ".returning(" in src, "Must use RETURNING to detect a successful claim"


def test_reject_other_assignments_is_bulk_update():
    func = repo_mod.MobilityRepository.reject_other_assignments
    src = inspect.getsource(func)
    assert "update(ServiceAssignment)" in src, "Must use a single bulk UPDATE"
    # Vulnerable pattern: `for assignment in assignments` directly mutating attributes
    assert "for assignment in assignments" not in src, (
        "Vulnerable read-then-loop pattern still present"
    )
    assert "ServiceAssignment.status == \"pendiente\"" in src, (
        "Must filter by pending status to avoid clobbering already-resolved rows"
    )
