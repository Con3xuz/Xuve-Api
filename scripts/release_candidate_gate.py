from __future__ import annotations
import os

import subprocess
import sys
from pathlib import Path


def run_check(name: str, command: list[str], cwd: Path) -> int:
    print(f"\n[{name}]")
    print(f"  cwd={cwd}")
    print(f"  command={' '.join(command)}")
    result = subprocess.run(command, cwd=cwd)
    if result.returncode == 0:
        print(f"[{name}] OK")
    else:
        print(f"[{name}] FAILED (exit code {result.returncode})")
    return result.returncode


def main() -> int:
    backend_root = Path(__file__).resolve().parent.parent
    frontend_env = os.environ.get("FRONTEND_DIR")
    frontend_root = (
        Path(frontend_env)
        if frontend_env
        else (
            backend_root.parent / "Xuve-App"
            if (backend_root.parent / "Xuve-App").exists()
            else backend_root.parent / "frontend"
        )
    )
    npm_bin = "npm.cmd" if os.name == "nt" else "npm"

    checks: list[tuple[str, list[str], Path]] = [
        (
            "contract-regression-guard",
            [sys.executable, "scripts/contract_regression_guard.py"],
            backend_root,
        ),
        (
            "backend-release-suite",
            [sys.executable, "scripts/run_tests.py"],
            backend_root,
        ),
    ]
    if frontend_root.exists():
        checks.extend(
            [
                (
                    "frontend-typecheck",
                    [npm_bin, "exec", "--", "tsc", "--noEmit"],
                    frontend_root,
                ),
                (
                    "frontend-lint",
                    [npm_bin, "run", "lint"],
                    frontend_root,
                ),
            ]
        )

    for name, command, cwd in checks:
        status = run_check(name=name, command=command, cwd=cwd)
        if status != 0:
            return status

    print("\nRelease candidate gate status: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
