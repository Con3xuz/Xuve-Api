from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.responses import FileResponse
from starlette.requests import Request

from routes import upload_routes

pytestmark = pytest.mark.asyncio
SAFE_UPLOAD_FILENAME = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_1700000000.png"


class _ScalarOneOrNoneResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _OneResult:
    def __init__(self, value):
        self._value = value

    def one(self):
        return self._value


def _build_request(path: str) -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
    )


async def _call_get_uploaded_file(**kwargs):
    endpoint = getattr(upload_routes.get_uploaded_file, "__wrapped__", upload_routes.get_uploaded_file)
    return await endpoint(**kwargs)

async def test_check_quota_with_incoming_bytes_rejects_when_projected_file_count_exceeds_limit() -> None:
    user_id = uuid.uuid4()
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _ScalarOneOrNoneResult(user_id),
            _OneResult((upload_routes.MAX_FILES_PER_USER, 0)),
        ]
    )

    with pytest.raises(HTTPException) as exc_info:
        await upload_routes._check_quota_with_incoming_bytes(
            session,
            user_id=user_id,
            incoming_bytes=1024,
        )

    assert exc_info.value.status_code == 429
    assert "Cuota superada" in str(exc_info.value.detail)


async def test_check_quota_with_incoming_bytes_rejects_when_projected_bytes_exceed_limit() -> None:
    user_id = uuid.uuid4()
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _ScalarOneOrNoneResult(user_id),
            _OneResult((upload_routes.MAX_FILES_PER_USER - 1, upload_routes.MAX_BYTES_PER_USER)),
        ]
    )

    with pytest.raises(HTTPException) as exc_info:
        await upload_routes._check_quota_with_incoming_bytes(
            session,
            user_id=user_id,
            incoming_bytes=1,
        )

    assert exc_info.value.status_code == 429
    assert "Cuota superada" in str(exc_info.value.detail)


async def test_non_owner_cannot_access_file_without_bound_context() -> None:
    owner_id = uuid.uuid4()
    requester_id = uuid.uuid4()
    filename = SAFE_UPLOAD_FILENAME
    record = SimpleNamespace(
        filename=filename,
        user_id=owner_id,
        service_id=None,
        order_id=None,
    )
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_ScalarOneOrNoneResult(record)])

    with pytest.raises(HTTPException) as exc_info:
        await _call_get_uploaded_file(
            request=_build_request(f"/api/uploads/{filename}"),
            filename=filename,
            user={"user_id": str(requester_id)},
            session=session,
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Acceso denegado"


async def test_non_owner_can_access_file_only_when_authorized_in_exact_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    owner_id = uuid.uuid4()
    requester_id = uuid.uuid4()
    service_id = uuid.uuid4()
    filename = SAFE_UPLOAD_FILENAME
    file_path = tmp_path / filename
    file_path.write_bytes(b"\x89PNG\r\n\x1a\ntest")

    monkeypatch.setattr(upload_routes, "UPLOAD_DIR", str(tmp_path))

    record = SimpleNamespace(
        filename=filename,
        user_id=owner_id,
        service_id=service_id,
        order_id=None,
    )
    service = SimpleNamespace(
        id=service_id,
        client_id=owner_id,
        assigned_driver_id=requester_id,
    )
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _ScalarOneOrNoneResult(record),
            _ScalarOneOrNoneResult(service),
        ]
    )

    response = await _call_get_uploaded_file(
        request=_build_request(f"/api/uploads/{filename}"),
        filename=filename,
        user={"user_id": str(requester_id)},
        session=session,
    )

    assert isinstance(response, FileResponse)


async def test_upload_filename_validator_rejects_legacy_or_traversal_names() -> None:
    assert upload_routes._validate_stored_upload_filename(SAFE_UPLOAD_FILENAME) == SAFE_UPLOAD_FILENAME
    assert upload_routes._build_upload_url(SAFE_UPLOAD_FILENAME) == f"/api/uploads/{SAFE_UPLOAD_FILENAME}"

    for unsafe_name in ["test_private.png", "../" + SAFE_UPLOAD_FILENAME, SAFE_UPLOAD_FILENAME.upper()]:
        with pytest.raises(HTTPException) as exc_info:
            upload_routes._validate_stored_upload_filename(unsafe_name)
        assert exc_info.value.status_code == 400
