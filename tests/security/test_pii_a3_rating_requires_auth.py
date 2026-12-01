"""PII-A3 regression: GET /trust/users/{user_id}/rating must require auth.

We inspect the FastAPI route to confirm ``get_current_user`` is among its
dependencies. This catches regressions where the dependency is removed or
the endpoint is exposed publicly again.
"""
from __future__ import annotations

import inspect

from utils.auth import get_current_user


def test_user_rating_endpoint_requires_get_current_user():
    from routes import trust_routes  # imported lazily to honor monkeypatched env

    target = None
    for route in trust_routes.router.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if path.endswith("/users/{user_id}/rating") and "GET" in methods:
            target = route
            break

    assert target is not None, "GET /users/{user_id}/rating route not found"

    endpoint = target.endpoint
    sig = inspect.signature(endpoint)

    auth_param = None
    for name, param in sig.parameters.items():
        default = param.default
        # FastAPI's Depends wraps the callable in `.dependency`
        dependency = getattr(default, "dependency", None)
        if dependency is get_current_user:
            auth_param = name
            break

    assert auth_param is not None, (
        "GET /users/{user_id}/rating must declare Depends(get_current_user)"
    )
