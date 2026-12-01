"""I-A1 regression: docker-compose.yml must NOT publish backend port 8000.

The backend listens on 8000 internally; only nginx is allowed to publish
ports to the host. This guards against an operator accidentally re-introducing
``ports: ["8000:8000"]`` in the backend service. We parse the YAML with a
minimal indentation-aware scanner so the test has zero third-party dependencies.
"""
from __future__ import annotations

import re
from pathlib import Path


def _extract_service_block(text: str, service: str) -> str:
    """Return the indented block belonging to a top-level service entry."""
    lines = text.splitlines()
    out: list[str] = []
    in_services = False
    in_target = False
    target_indent: int | None = None

    for line in lines:
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if not in_services:
            if stripped.startswith("services:"):
                in_services = True
            continue
        if not in_target:
            if indent == 2 and stripped.startswith(f"{service}:"):
                in_target = True
                target_indent = indent
            continue
        # Inside the service block — stop when we see another sibling.
        if stripped and indent <= (target_indent or 0):
            break
        out.append(line)
    return "\n".join(out)


def test_backend_does_not_publish_8000_to_host():
    compose_path = Path(__file__).resolve().parents[2] / "docker-compose.yml"
    assert compose_path.exists(), f"docker-compose.yml not found at {compose_path}"

    text = compose_path.read_text(encoding="utf-8")
    backend_block = _extract_service_block(text, "backend")
    assert backend_block, "backend service block not found in docker-compose.yml"

    # Vulnerable pattern: a `ports:` key followed by an entry containing 8000.
    ports_match = re.search(
        r"^\s*ports:\s*\n((?:\s*-\s*.+\n?)+)",
        backend_block,
        flags=re.MULTILINE,
    )
    if ports_match:
        for raw in ports_match.group(1).splitlines():
            assert "8000" not in raw, (
                f"Backend service publishes port to host: {raw!r} — must use `expose` instead"
            )

    # Backend must still expose 8000 on the docker network for nginx.
    assert re.search(r"^\s*expose:\s*\n\s*-\s*\"?8000\"?", backend_block, flags=re.MULTILINE), (
        "Backend must `expose: [\"8000\"]` so nginx can reach it"
    )

    # Hardening: cap_drop ALL and no-new-privileges
    assert "no-new-privileges:true" in backend_block, (
        "Backend must set security_opt: no-new-privileges:true"
    )
    assert re.search(r"cap_drop:\s*\n\s*-\s*ALL", backend_block), (
        "Backend must drop ALL Linux capabilities"
    )
