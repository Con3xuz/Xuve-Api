from __future__ import annotations

import argparse
import json
from pathlib import Path


def _load_policy(path: Path) -> dict:
    if not path.exists():
        return {"enabled": False}
    with path.open("r", encoding="utf-8") as fp:
        return json.load(fp)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fail when deployment freeze policy is active."
    )
    parser.add_argument(
        "--freeze-file",
        default="ops/deployment-freeze.json",
        help="Path to deployment freeze JSON policy file.",
    )
    parser.add_argument(
        "--override",
        action="store_true",
        help="Allow deployment even if freeze is enabled.",
    )
    args = parser.parse_args()

    policy = _load_policy(Path(args.freeze_file))
    enabled = bool(policy.get("enabled", False))
    reason = str(policy.get("reason", "Deployment freeze active"))
    owner = str(policy.get("owner", "security"))

    if enabled and not args.override:
        print(f"DEPLOYMENT_FREEZE_ACTIVE: {reason} (owner={owner})")
        return 2

    if enabled and args.override:
        print(f"DEPLOYMENT_FREEZE_OVERRIDDEN: {reason} (owner={owner})")
        return 0

    print("DEPLOYMENT_FREEZE_INACTIVE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
