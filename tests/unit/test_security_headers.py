"""Regression tests for SecurityHeadersMiddleware.

These tests are the institutional memory of the Phase 4 hardening.
If any assertion fails, a required security header was removed or weakened.
Do not relax these tests without a documented security review.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_app() -> FastAPI:
    from server import SecurityHeadersMiddleware

    app = FastAPI()

    @app.get("/probe")
    async def probe() -> dict:
        return {"ok": True}

    app.add_middleware(SecurityHeadersMiddleware)
    return app


@pytest.fixture
def secured_app() -> FastAPI:
    return _make_app()


@pytest.fixture
async def client(secured_app: FastAPI) -> AsyncClient:
    async with AsyncClient(
        transport=ASGITransport(app=secured_app),
        base_url="http://testserver",
    ) as c:
        yield c


# ---------------------------------------------------------------------------
# HSTS
# ---------------------------------------------------------------------------

class TestHSTS:
    async def test_hsts_present(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert "strict-transport-security" in r.headers

    async def test_hsts_max_age_one_year(self, client: AsyncClient) -> None:
        hsts = r.headers["strict-transport-security"] if (r := await client.get("/probe")) else ""
        r = await client.get("/probe")
        hsts = r.headers["strict-transport-security"]
        assert "max-age=31536000" in hsts

    async def test_hsts_includes_subdomains(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert "includeSubDomains" in r.headers["strict-transport-security"]

    async def test_hsts_preload_eligible(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert "preload" in r.headers["strict-transport-security"]


# ---------------------------------------------------------------------------
# Core security headers
# ---------------------------------------------------------------------------

class TestCoreHeaders:
    async def test_x_content_type_options_nosniff(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert r.headers.get("x-content-type-options") == "nosniff"

    async def test_x_frame_options_deny(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert r.headers.get("x-frame-options") == "DENY"

    async def test_referrer_policy(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert r.headers.get("referrer-policy") == "strict-origin-when-cross-origin"

    async def test_cross_origin_opener_policy(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert r.headers.get("cross-origin-opener-policy") == "same-origin"

    async def test_cross_origin_resource_policy(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert r.headers.get("cross-origin-resource-policy") == "same-site"

    async def test_x_permitted_cross_domain_policies_none(self, client: AsyncClient) -> None:
        r = await client.get("/probe")
        assert r.headers.get("x-permitted-cross-domain-policies") == "none"


# ---------------------------------------------------------------------------
# Content-Security-Policy directives
# ---------------------------------------------------------------------------

class TestCSP:
    async def _csp(self, client: AsyncClient) -> str:
        r = await client.get("/probe")
        return r.headers.get("content-security-policy", "")

    async def test_csp_present(self, client: AsyncClient) -> None:
        assert await self._csp(client) != ""

    async def test_csp_default_src_self(self, client: AsyncClient) -> None:
        assert "default-src 'self'" in await self._csp(client)

    async def test_csp_object_src_none(self, client: AsyncClient) -> None:
        """Blocks Flash/Java/ActiveX/PDF-embed plugins."""
        assert "object-src 'none'" in await self._csp(client)

    async def test_csp_base_uri_self(self, client: AsyncClient) -> None:
        """Prevents base-tag injection attacks."""
        assert "base-uri 'self'" in await self._csp(client)

    async def test_csp_frame_ancestors_none(self, client: AsyncClient) -> None:
        """Blocks clickjacking in modern browsers (complements X-Frame-Options)."""
        assert "frame-ancestors 'none'" in await self._csp(client)

    async def test_csp_form_action_self(self, client: AsyncClient) -> None:
        """Prevents form-based data exfiltration to external domains."""
        assert "form-action 'self'" in await self._csp(client)


# ---------------------------------------------------------------------------
# Permissions-Policy
# ---------------------------------------------------------------------------

class TestPermissionsPolicy:
    async def _pp(self, client: AsyncClient) -> str:
        r = await client.get("/probe")
        return r.headers.get("permissions-policy", "")

    async def test_permissions_policy_present(self, client: AsyncClient) -> None:
        assert await self._pp(client) != ""

    async def test_camera_disabled(self, client: AsyncClient) -> None:
        assert "camera=()" in await self._pp(client)

    async def test_microphone_disabled(self, client: AsyncClient) -> None:
        assert "microphone=()" in await self._pp(client)

    async def test_geolocation_disabled(self, client: AsyncClient) -> None:
        assert "geolocation=()" in await self._pp(client)

    async def test_payment_disabled(self, client: AsyncClient) -> None:
        assert "payment=()" in await self._pp(client)

    async def test_usb_disabled(self, client: AsyncClient) -> None:
        assert "usb=()" in await self._pp(client)


# ---------------------------------------------------------------------------
# Middleware correctness: no duplication, all response types covered
# ---------------------------------------------------------------------------

class TestMiddlewareCorrectness:
    async def test_headers_not_duplicated_when_route_sets_same_header(self) -> None:
        """Middleware must skip headers already set by the route handler."""
        from server import SecurityHeadersMiddleware

        app = FastAPI()

        @app.get("/pre-set")
        async def pre_set() -> JSONResponse:
            return JSONResponse(
                {"ok": True},
                headers={"x-content-type-options": "nosniff"},
            )

        app.add_middleware(SecurityHeadersMiddleware)

        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as c:
            r = await c.get("/pre-set")

        occurrences = [v for k, v in r.headers.items() if k.lower() == "x-content-type-options"]
        assert len(occurrences) == 1, (
            f"Header 'x-content-type-options' duplicated — got {occurrences}"
        )

    async def test_non_http_scope_passes_through(self) -> None:
        """WebSocket scopes must not be blocked by the middleware."""
        from server import SecurityHeadersMiddleware

        received: list[str] = []

        async def inner_app(scope, receive, send) -> None:  # type: ignore[type-arg]
            received.append(scope["type"])

        mw = SecurityHeadersMiddleware(inner_app)
        await mw({"type": "websocket"}, None, None)  # type: ignore[arg-type]
        assert received == ["websocket"]

    async def test_all_required_headers_present_in_single_request(
        self, client: AsyncClient
    ) -> None:
        """Smoke test: a single request must contain every required header."""
        required = [
            "strict-transport-security",
            "x-content-type-options",
            "x-frame-options",
            "content-security-policy",
            "referrer-policy",
            "permissions-policy",
            "cross-origin-opener-policy",
            "cross-origin-resource-policy",
            "x-permitted-cross-domain-policies",
        ]
        r = await client.get("/probe")
        missing = [h for h in required if h not in r.headers]
        assert not missing, f"Missing security headers: {missing}"
