"""The false-alarm eval: replay merged pull requests under the strict profile (spec 03 section 10).

Run as `python -m evals.historical_replay.harness`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from patch_evidence import pipeline
from patch_evidence.config import Config, with_overrides

PINNED = Path(__file__).parent / "prs.json"
MAX_FAIL_PERCENT = 5.0
STRICT_FAIL_ON: tuple[str, ...] = ("new_test_failures", "pre_pass_tests")
MAX_REPOS = 3

_MAX_LIST_BYTES = 1_000_000
_GIT_TIMEOUT_S = 600
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
_SHA = re.compile(r"[0-9a-f]{40}")


class PinnedListError(Exception):
    """The pinned list cannot be used; the message names the entry."""


@dataclass(frozen=True)
class PinnedPr:
    repo: str  # owner/name
    number: int
    base_sha: str
    head_sha: str


Runner = Callable[[PinnedPr], Mapping[str, object]]


def _read_array(path: Path) -> list[object]:
    try:
        with path.open("rb") as handle:
            data = handle.read(_MAX_LIST_BYTES + 1)
    except OSError as exc:
        raise PinnedListError(f"cannot read {path.name}: {exc.strerror}") from exc
    if len(data) > _MAX_LIST_BYTES:
        raise PinnedListError(f"{path.name} is too large (over {_MAX_LIST_BYTES} bytes)")
    try:
        payload: object = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise PinnedListError(f"{path.name} is not UTF-8 JSON") from exc
    if not isinstance(payload, list):
        raise PinnedListError(f"{path.name} does not hold an array")
    return cast("list[object]", payload)


def _text(entry: Mapping[str, object], where: str, field: str, pattern: re.Pattern[str]) -> str:
    value = entry.get(field)
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise PinnedListError(f"{where}.{field}: missing or not in the expected form")
    return value


def _entry(raw: object, where: str) -> PinnedPr:
    if not isinstance(raw, dict):
        raise PinnedListError(f"{where}: not an object")
    entry = cast("dict[str, object]", raw)
    repo = _text(entry, where, "repo", _REPO)
    number = entry.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise PinnedListError(f"{where}.number: missing or not an integer of 1 or more")
    return PinnedPr(
        repo=repo,
        number=number,
        base_sha=_text(entry, where, "base_sha", _SHA),
        head_sha=_text(entry, where, "head_sha", _SHA),
    )


def load_list(path: Path = PINNED) -> list[PinnedPr]:
    entries = _read_array(path)
    if not entries:
        raise PinnedListError(f"{path.name} is empty")
    prs: list[PinnedPr] = []
    seen: set[tuple[str, int]] = set()
    repos: set[str] = set()
    for index, raw in enumerate(entries):
        where = f"prs[{index}]"
        pr = _entry(raw, where)
        key = (pr.repo.lower(), pr.number)
        if key in seen:
            raise PinnedListError(f"{where}: repeats an earlier repo and number")
        seen.add(key)
        repos.add(key[0])
        if len(repos) > MAX_REPOS:
            raise PinnedListError(f"{where}: more than {MAX_REPOS} repositories")
        prs.append(pr)
    return prs


def _mapping(value: object) -> Mapping[str, object]:
    """``value`` when it is a mapping, else an empty one."""
    return cast("Mapping[str, object]", value) if isinstance(value, Mapping) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def within_budget(report: Mapping[str, object]) -> bool:
    budget = _mapping(report.get("budget"))
    used = _number(budget.get("used_seconds"))
    total = _number(budget.get("total_minutes"))
    if used is not None and total is not None and used <= total * 60:
        return True
    checks = report.get("checks")
    if not isinstance(checks, list):
        return False
    return any(
        _mapping(check).get("status") == "skipped"
        and _mapping(_mapping(check).get("evidence")).get("reason") == "budget"
        for check in cast("list[object]", checks)
    )


def _percent(count: int, total: int) -> float:
    return round(100 * count / total, 1) if total else 0.0


def replay(prs: Sequence[PinnedPr], runner: Runner) -> dict[str, object]:
    failed = within = errors = 0
    for pr in prs:
        try:
            report = _mapping(runner(pr))
            status = _mapping(report.get("summary")).get("status")
        except Exception as exc:  # noqa: BLE001 - one broken replay must not end the eval
            print(f"historical-replay: {pr.repo}#{pr.number}: {exc}", file=sys.stderr)
            errors += 1
            continue
        if not isinstance(status, str):
            errors += 1
            continue
        failed += status == "fail"
        within += within_budget(report)
    total = len(prs)
    return {
        "total": total,
        "fail": failed,
        "fail_percent": _percent(failed, total),
        "within_budget": within,
        "within_budget_percent": _percent(within, total),
        "errors": errors,
    }


def meets_targets(summary: Mapping[str, object]) -> bool:
    total = _number(summary.get("total"))
    fail_percent = _number(summary.get("fail_percent"))
    within = _number(summary.get("within_budget_percent"))
    if total is None or fail_percent is None or within is None:
        return False
    return total > 0 and fail_percent <= MAX_FAIL_PERCENT and within == 100.0


def _git(*args: str) -> None:
    """One read-only git command that can neither prompt nor use stored credentials."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": ""}
    subprocess.run(
        ["git", "-c", "credential.helper=", *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT_S,
        check=True,
    )


def clone_runner(workdir: Path, sandbox_image: str | None = None) -> Runner:
    """The real runner. Another project's tests run only in a container: no host fall-back."""

    def run(pr: PinnedPr) -> Mapping[str, object]:
        clone = workdir / pr.repo.replace("/", "__")
        if not (clone / ".git").is_dir():
            # Cloned aside and renamed, so a killed clone is never taken for a finished one.
            partial = clone.with_name(clone.name + ".partial")
            workdir.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(partial, ignore_errors=True)
            _git("clone", "--no-checkout", f"https://github.com/{pr.repo}.git", str(partial))
            partial.rename(clone)
        _git("-C", str(clone), "fetch", "origin", pr.base_sha, pr.head_sha)
        return pipeline.analyse(
            clone,
            base=pr.base_sha,
            head=pr.head_sha,
            slug=pr.repo,
            pr=pr.number,
            config=with_overrides(Config(), fail_on=STRICT_FAIL_ON),
            sandbox_mode="container",
            sandbox_image=sandbox_image,
        )

    return run


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="historical-replay",
        description="Replay pinned merged pull requests under the strict fail_on profile.",
    )
    parser.add_argument("--list", type=Path, default=PINNED, dest="pinned", metavar="PATH")
    parser.add_argument("--workdir", type=Path, metavar="DIR", help="kept, so clones are reused")
    parser.add_argument(
        "--sandbox-image", metavar="IMAGE", help="image of the container sandbox (required)"
    )
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else 2
    pinned = cast(Path, args.pinned)
    given = cast("Path | None", args.workdir)
    image = cast("str | None", args.sandbox_image)

    if not pinned.exists():
        print(
            f"historical-replay: no list at {pinned}: the operator supplies it, "
            "in the format of prs.example.json",
            file=sys.stderr,
        )
        return 2
    try:
        prs = load_list(pinned)
    except PinnedListError as exc:
        print(f"historical-replay: {exc}", file=sys.stderr)
        return 2
    if not image:
        print(
            "historical-replay: --sandbox-image is required: "
            "other projects' tests run only in a container",
            file=sys.stderr,
        )
        return 2

    if given is not None:
        summary = replay(prs, clone_runner(given.resolve(), image))
    else:
        with tempfile.TemporaryDirectory(prefix="patch-evidence-replay-") as tmp:
            summary = replay(prs, clone_runner(Path(tmp).resolve(), image))

    if cast(bool, args.json):
        print(json.dumps(summary))
    else:
        for key, value in summary.items():
            print(f"{key}: {value}")
    return 0 if meets_targets(summary) else 1


if __name__ == "__main__":
    sys.exit(main())
