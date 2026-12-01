from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "pytest_jwt_secret_for_tests_only")
os.environ.setdefault(
    "OMNI_ENCRYPTION_KEY",
    "pytest_encryption_key_for_tests_only",
)
os.environ.setdefault(
    "UPLOAD_URL_SIGNING_SECRET",
    "pytest_upload_url_signing_secret_for_tests_only",
)
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/omni_superapp_test",
)


@pytest.fixture
def async_session_mock() -> AsyncMock:
    session = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session


@pytest.fixture
def auth_test_app() -> FastAPI:
    from routes.auth_routes import router as auth_router

    app = FastAPI()
    app.include_router(auth_router, prefix="/api")
    return app


@pytest.fixture
def override_auth_service(auth_test_app: FastAPI) -> Callable[[Any], None]:
    from routes.auth_routes import get_auth_service

    def _override(service: Any) -> None:
        auth_test_app.dependency_overrides[get_auth_service] = lambda: service

    return _override


@pytest_asyncio.fixture
async def auth_client(auth_test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=auth_test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    auth_test_app.dependency_overrides.clear()
