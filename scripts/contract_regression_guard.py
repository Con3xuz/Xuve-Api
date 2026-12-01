from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Violation:
    file_path: Path
    line_number: int
    reason: str
    line: str


LEGACY_ROLE_LITERALS = (
    "driver",
    "socio_conductor",
    "socio_repartidor",
    "socio_comercial",
)

LEGACY_ROLE_LITERAL_PATTERN = re.compile(
    r"(?P<quote>['\"])(?:"
    + "|".join(LEGACY_ROLE_LITERALS)
    + r")(?P=quote)"
)
LEGACY_ROLE_EMITTER_PATTERN = re.compile(r"\bmap_role_to_legacy_contract\b")


def _iter_runtime_files(repo_root: Path, backend_root: Path) -> list[Path]:
    runtime_roots = [
        backend_root / "application" / "services",
        backend_root / "routes",
    ]
    for candidate in (repo_root / "frontend", repo_root.parent / "Xuve-App"):
        if (candidate / "app").exists():
            runtime_roots.append(candidate / "app")
        if (candidate / "src").exists():
            runtime_roots.append(candidate / "src")
    extensions = {".py", ".ts", ".tsx"}
    skipped_path_parts = {"node_modules", ".agents", "__pycache__", "dist", "build"}

    discovered: set[Path] = set()
    for root in runtime_roots:
        if not root.exists():
            continue
        for file_path in root.rglob("*"):
            if not file_path.is_file():
                continue
            if file_path.suffix not in extensions:
                continue
            if any(part in skipped_path_parts for part in file_path.parts):
                continue
            discovered.add(file_path)
    return sorted(discovered)


def _is_comment_line(line: str) -> bool:
    stripped = line.strip()
    return (
        not stripped
        or stripped.startswith("#")
        or stripped.startswith("//")
        or stripped.startswith("*")
        or stripped.startswith("/*")
        or stripped.startswith("*/")
    )


def _scan_file_for_legacy_literals(file_path: Path) -> list[Violation]:
    violations: list[Violation] = []
    content = file_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    for line_number, line in enumerate(content, start=1):
        if _is_comment_line(line):
            continue
        if LEGACY_ROLE_LITERAL_PATTERN.search(line):
            violations.append(
                Violation(
                    file_path=file_path,
                    line_number=line_number,
                    reason="legacy-role-literal",
                    line=line.rstrip(),
                )
            )
    return violations


def _scan_file_for_legacy_emitter_usage(file_path: Path) -> list[Violation]:
    violations: list[Violation] = []
    content = file_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    for line_number, line in enumerate(content, start=1):
        if _is_comment_line(line):
            continue
        if LEGACY_ROLE_EMITTER_PATTERN.search(line):
            violations.append(
                Violation(
                    file_path=file_path,
                    line_number=line_number,
                    reason="legacy-role-output-emitter",
                    line=line.rstrip(),
                )
            )
    return violations


def _print_violations(repo_root: Path, violations: list[Violation]) -> None:
    print("Contract regression guard: FAILED")
    print(f"Se detectaron {len(violations)} violaciones:")
    for violation in violations:
        try:
            relative_path = violation.file_path.relative_to(repo_root)
        except ValueError:
            relative_path = violation.file_path
        print(
            f" - [{violation.reason}] {relative_path}:{violation.line_number} -> {violation.line}"
        )


def main() -> int:
    backend_root = Path(__file__).resolve().parent.parent
    repo_root = backend_root
    files = _iter_runtime_files(repo_root=repo_root, backend_root=backend_root)

    violations: list[Violation] = []
    for file_path in files:
        violations.extend(_scan_file_for_legacy_literals(file_path))
        violations.extend(_scan_file_for_legacy_emitter_usage(file_path))

    if violations:
        _print_violations(repo_root=repo_root, violations=violations)
        return 1

    print("Contract regression guard: OK")
    print(
        "No se detectaron literales de roles legacy ni emisores legacy en código runtime."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
