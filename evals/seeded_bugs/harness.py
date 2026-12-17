"""The seeded-bug eval: does the evidence point at a known regression? (spec 03 section 10)

Run as `python -m evals.seeded_bugs.harness`.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from patch_evidence import pipeline

FIXTURES = Path(__file__).parent / "fixtures"
TARGET_PERCENT = 60.0
CASES = 10

_SEED = 1337
_MAX_MANIFEST_BYTES = 65_536
_NAME = re.compile(r"[a-z0-9_]+")
_GIT = (
    "git",
    "-c",
    "user.name=seeded-bugs",
    "-c",
    "user.email=seeded-bugs@example.invalid",
    "-c",
    "commit.gpgsign=false",
)


@dataclass(frozen=True)
class Case:
    name: str
    base: Path  # folder holding the library before the regression
    head: Path  # folder holding it after
    unit: str  # the regressed unit, "module.name"


def _read_unit(folder: Path) -> str:
    """The manifest's `unit`; `ValueError` (without the fixture's name) when it is unusable."""
    manifest = folder / "manifest.json"
    if not manifest.is_file():
        raise ValueError("manifest.json is missing")
    for side in ("base", "head"):
        if not (folder / side).is_dir():
            raise ValueError(f"{side}/ is missing")
    if manifest.stat().st_size > _MAX_MANIFEST_BYTES:
        raise ValueError("manifest.json is too large")
    try:
        data: object = json.loads(manifest.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("manifest.json is not UTF-8 JSON") from None
    if not isinstance(data, dict):
        raise ValueError("manifest.json is not an object")  # noqa: TRY004 (contract)
    fields = cast("dict[str, object]", data)
    unit, description = fields.get("unit"), fields.get("description")
    parts = unit.split(".") if isinstance(unit, str) else []
    if len(parts) < 2 or not all(part.isidentifier() for part in parts):
        raise ValueError("unit is not a dotted name")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("description is not a non-empty string")
    return ".".join(parts)


def load_cases(root: Path = FIXTURES) -> list[Case]:
    if not root.is_dir():
        raise ValueError(f"{root} is not a folder")
    cases: list[Case] = []
    for folder in sorted(root.iterdir(), key=lambda path: path.name):
        name = folder.name
        if name.startswith((".", "_")) or not folder.is_dir():
            continue
        if not _NAME.fullmatch(name):
            raise ValueError(f"fixture {name}: the name must match [a-z0-9_]+")
        try:
            unit = _read_unit(folder)
        except ValueError as error:
            raise ValueError(f"fixture {name}: {error}") from None
        cases.append(Case(name=name, base=folder / "base", head=folder / "head", unit=unit))
    return cases


def _mappings(value: object) -> list[Mapping[str, object]]:
    """The mappings in `value` when it is a list, else nothing."""
    if not isinstance(value, list):
        return []
    items = cast("list[object]", value)
    return [cast("Mapping[str, object]", item) for item in items if isinstance(item, Mapping)]


def _check(report: Mapping[str, object], check_id: str) -> tuple[bool, Mapping[str, object]]:
    """Whether the check warns or fails, and its evidence."""
    for check in _mappings(report.get("checks")):
        if check.get("id") == check_id:
            evidence = check.get("evidence")
            if not isinstance(evidence, Mapping):
                break
            return check.get("status") in ("warn", "fail"), cast("Mapping[str, object]", evidence)
    return False, {}


def _survives_in(span: Mapping[str, object], survivors: list[Mapping[str, object]]) -> bool:
    file, lines = span.get("file"), span.get("lines")
    if not isinstance(file, str) or not isinstance(lines, list):
        return False
    bounds = cast("list[object]", lines)
    if len(bounds) != 2:
        return False
    start, end = bounds
    if not isinstance(start, int) or not isinstance(end, int):
        return False
    for survivor in survivors:
        line = survivor.get("line")
        if survivor.get("file") == file and isinstance(line, int) and start <= line <= end:
            return True
    return False


def flagged(report: Mapping[str, object], unit: str) -> bool:
    noted, differential = _check(report, "differential.behaviour")
    if noted and any(
        entry.get("name") == unit and entry.get("outcome") == "diverged"
        for entry in _mappings(differential.get("units"))
    ):
        return True
    noted, mutation = _check(report, "mutation.changed_lines")
    if not noted:
        return False
    _, diff = _check(report, "diff.units")
    survivors = _mappings(mutation.get("survivors"))
    return any(
        _survives_in(entry, survivors)
        for entry in _mappings(diff.get("units"))
        if entry.get("name") == unit
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run([*_GIT, *args], cwd=repo, check=True, capture_output=True)


def _commit(repo: Path, source: Path, message: str) -> None:
    """Replace the repository's files with those of `source` and commit them."""
    for path in repo.iterdir():
        if path.is_file():
            path.unlink()
    for path in source.iterdir():
        if path.is_file():
            shutil.copyfile(path, repo / path.name)
    # `-f`: a machine-wide ignore file must not drop a fixture's file.
    _git(repo, "add", "--all", "--force")
    _git(repo, "commit", "--quiet", "--message", message)


def run_case(case: Case, workdir: Path) -> dict[str, object]:
    repo = workdir / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _commit(repo, case.base, "base")
    _git(repo, "checkout", "--quiet", "-b", "pr")
    _commit(repo, case.head, "head")
    return pipeline.analyse(
        repo,
        base="main",
        head="pr",
        seed=_SEED,
        slug=f"seeded-bugs/{case.name}",
        sandbox_mode="none",
    )


def score(results: Mapping[str, bool]) -> float:
    if not results:
        return 0.0
    return round(100 * sum(1 for value in results.values() if value) / len(results), 1)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.seeded_bugs.harness",
        description="Does the evidence point at a known regression?",
    )
    parser.add_argument("--fixtures", type=Path, default=FIXTURES, metavar="DIR")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code == 0 else 2
    try:
        cases = load_cases(args.fixtures)
    except ValueError as error:
        print(f"seeded-bugs: {' '.join(str(error).split())}", file=sys.stderr)
        return 2
    results: dict[str, bool] = {}
    errors: list[str] = []
    for case in cases:
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workdir:
                results[case.name] = flagged(run_case(case, Path(workdir)), case.unit)
            outcome = "flagged" if results[case.name] else "missed"
        except Exception as error:  # noqa: BLE001 (one broken case must not end the eval)
            results[case.name] = False
            errors.append(case.name)
            outcome = f"error ({type(error).__name__})"
        if not args.json:
            print(f"{case.name}: {outcome}", flush=True)
    percent = score(results)
    hits = sum(1 for value in results.values() if value)
    if args.json:
        summary = {
            "cases": results,
            "errors": sorted(errors),
            "flagged": hits,
            "total": len(results),
            "score": percent,
            "target": TARGET_PERCENT,
        }
        print(json.dumps(summary))
    else:
        print(f"score: {percent:.1f}% ({hits}/{len(results)}), target {TARGET_PERCENT:.1f}%")
    return 0 if percent >= TARGET_PERCENT else 1


if __name__ == "__main__":
    sys.exit(main())
