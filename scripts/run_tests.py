from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main() -> int:
    backend_root = Path(__file__).resolve().parent.parent
    targets = [
        "tests/unit/test_canonical_contract.py",
        "tests/unit/test_kyc_service_roles.py",
        "tests/unit/test_wallet_service.py",
        "tests/unit/test_mobility_service.py",
        "tests/unit/test_market_service.py",
        "tests/integration/test_auth_api.py",
        "tests/integration/test_wallet_api.py",
        "tests/integration/test_services_api.py",
        "tests/integration/test_market_api.py",
        "tests/integration/test_observability_api.py",
        "tests/e2e/test_mvp_api_flows.py",
    ]

    command = [sys.executable, "-m", "pytest", "-q", *targets]
    print("Running release candidate backend test suite:")
    print(f"  {' '.join(command)}")
    result = subprocess.run(command, cwd=backend_root)

    if result.returncode == 0:
        print("\nRelease candidate backend test suite status: OK")
    else:
        print(
            f"\nRelease candidate backend test suite status: FAILED (exit code {result.returncode})"
        )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
