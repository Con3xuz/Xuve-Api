from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

import server

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def server_client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def test_health_returns_runtime_metadata(server_client: AsyncClient) -> None:
    response = await server_client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "healthy"
    assert payload["service"]
    assert payload["version"] == "2.0"
    assert isinstance(payload["uptime_seconds"], int)
    assert "timestamp" in payload


async def test_health_propagates_request_id_header(server_client: AsyncClient) -> None:
    response = await server_client.get(
        "/api/health",
        headers={"X-Request-ID": "req-test-123"},
    )

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "req-test-123"


async def test_readiness_returns_200_when_dependencies_are_ready(
    server_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_readiness() -> dict[str, object]:
        return {
            "status": "ready",
            "service": "omni-superapp-backend",
            "version": "2.0",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "checks": {"database": {"status": "ok"}},
        }

    monkeypatch.setattr(server, "evaluate_readiness", _fake_readiness)
    response = await server_client.get("/api/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


async def test_readiness_returns_503_when_dependencies_are_degraded(
    server_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_readiness() -> dict[str, object]:
        return {
            "status": "degraded",
            "service": "omni-superapp-backend",
            "version": "2.0",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "checks": {"database": {"status": "error", "error": "ConnectionError"}},
        }

    monkeypatch.setattr(server, "evaluate_readiness", _fake_readiness)
    response = await server_client.get("/api/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["checks"]["database"]["status"] == "error"
