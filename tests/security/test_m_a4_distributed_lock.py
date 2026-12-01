"""M-A4 regression: ``expire_stale_services`` must be guarded by a Redis
distributed lock so concurrent workers do not double-process / double-alert.
We assert (a) the helper exists and uses SET NX semantics, and (b) the
mobility service awaits it before the heavy work runs.
"""
from __future__ import annotations

import inspect

from application.services.mobility_service import MobilityService
from utils import distributed_lock


def test_distributed_lock_uses_set_nx():
    src = inspect.getsource(distributed_lock.acquire)
    assert "nx=True" in src, "Lock must rely on SET NX EX semantics"
    assert "ex=" in src, "Lock must set a TTL to avoid permanent lockouts"


def test_release_script_validates_owner():
    src = distributed_lock._RELEASE_SCRIPT
    assert "redis.call('get', KEYS[1])" in src
    assert "ARGV[1]" in src, "Release script must compare token to avoid releasing someone else's lock"
    assert "redis.call('del', KEYS[1])" in src


def test_expire_stale_services_uses_lock():
    src = inspect.getsource(MobilityService.expire_stale_services)
    assert "_acquire_lock" in src, (
        "expire_stale_services must wrap its work with the distributed lock"
    )
    assert "mobility:expire_stale_services" in src, (
        "Lock name must be stable so all workers contend for the same key"
    )
    assert "if not got_lock" in src, "Must short-circuit when lock is held by another worker"
