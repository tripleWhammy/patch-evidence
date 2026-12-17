"""Helpers shared by the O9 tests: fixture repositories and trees, a fake sandbox, a sample report.

Not a test module. Nothing here reaches the network or a container runtime.
"""

from __future__ import annotations

import difflib
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from patch_evidence.adapters.base import RunContext
from patch_evidence.config import Config
from patch_evidence.report.digest import report_digest
from patch_evidence.sandbox import LocalSandbox, RunResult, Sandbox
from patch_evidence.workspace import Hunk

BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
SCHEMA_ID = "https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1"


def git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    done = subprocess.run(
        ["git", "-C", str(repo), *identity, *args], check=True, capture_output=True, text=True
    )
    return done.stdout


def write_files(root: Path, files: Mapping[str, str | None]) -> None:
    """Write each file under ``root``; a ``None`` value deletes the file."""
    for rel, text in files.items():
        path = root / rel
        if text is None:
            path.unlink(missing_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def make_repo(root: Path, base: Mapping[str, str], head: Mapping[str, str | None]) -> Path:
    """A git repository at ``root/repo``: ``base`` committed on `main`, then ``head`` laid over it
    and committed on branch `pr` (which is left checked out)."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    write_files(repo, base)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "checkout", "-q", "-b", "pr")
    write_files(repo, head)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    return repo


def sha(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).strip()


def make_trees(
    root: Path, base: Mapping[str, str], head: Mapping[str, str | None]
) -> tuple[Path, Path]:
    """Two plain folders, ``root/base`` and ``root/head`` (base with ``head`` laid over it)."""
    base_tree, head_tree = root / "base", root / "head"
    base_tree.mkdir(parents=True)
    head_tree.mkdir(parents=True)
    write_files(base_tree, base)
    write_files(head_tree, base)
    write_files(head_tree, head)
    return base_tree, head_tree


def _files(tree: Path) -> dict[str, str]:
    return {
        path.relative_to(tree).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(tree.rglob("*"))
        if path.is_file()
        and ".patch-evidence" not in path.parts
        and "__pycache__" not in path.parts
    }


def tree_changes(base_tree: Path, head_tree: Path) -> list[tuple[str, str]]:
    """``(status, path)`` pairs as `workspace.changed_files` gives them, from two folders."""
    base, head = _files(base_tree), _files(head_tree)
    out: list[tuple[str, str]] = []
    for path in sorted(base.keys() | head.keys()):
        if path not in base:
            out.append(("A", path))
        elif path not in head:
            out.append(("D", path))
        elif base[path] != head[path]:
            out.append(("M", path))
    return out


def tree_hunks(base_tree: Path, head_tree: Path) -> dict[str, list[Hunk]]:
    """Head-side hunks per added or modified file, as `workspace.diff_hunks` gives them."""
    base, head = _files(base_tree), _files(head_tree)
    out: dict[str, list[Hunk]] = {}
    for path, text in head.items():
        old = base.get(path, "").splitlines()
        new = text.splitlines()
        hunks: list[Hunk] = []
        for tag, _, _, j1, j2 in difflib.SequenceMatcher(
            None, old, new, autojunk=False
        ).get_opcodes():
            if tag in ("replace", "insert"):
                hunks.append(Hunk(start=j1 + 1, count=j2 - j1))
            elif tag == "delete":
                hunks.append(Hunk(start=j1, count=0))
        if hunks and base.get(path) != text:
            out[path] = hunks
    return out


class FakeSandbox:
    """A `Sandbox` that runs nothing: it records each call and hands back scripted results."""

    def __init__(
        self,
        results: Sequence[RunResult] | Callable[[Sequence[str]], RunResult] = (),
        kind: Literal["container", "none"] = "none",
    ) -> None:
        self.kind: Literal["container", "none"] = kind
        self.calls: list[dict[str, Any]] = []
        self.events: list[str] = []
        self._results = results

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout: float,
        env: Mapping[str, str] | None = None,
        max_output: int = 1_000_000,
    ) -> RunResult:
        self.calls.append({"argv": list(argv), "cwd": cwd, "timeout": timeout, "env": env})
        self.events.append("run")
        if callable(self._results):
            return self._results(argv)
        index = len(self.calls) - 1
        if index < len(self._results):
            return self._results[index]
        return RunResult(returncode=0, stdout="", stderr="")

    def network_off(self) -> None:
        self.events.append("network_off")

    def close(self) -> None:
        self.events.append("close")


def make_ctx(
    base_tree: Path,
    head_tree: Path,
    *,
    config: Config | None = None,
    sandbox: Sandbox | None = None,
    changes: Sequence[tuple[str, str]] | None = None,
    hunks: Mapping[str, Sequence[Hunk]] | None = None,
    seed: int = 1337,
    deadline: float | None = None,
    clock: Callable[[], float] | None = None,
) -> RunContext:
    """A context over two folders. Changes and hunks are worked out from the folders unless given;
    the sandbox is a real `LocalSandbox` unless given."""
    extra: dict[str, Any] = {}
    if deadline is not None:
        extra["deadline"] = deadline
    if clock is not None:
        extra["clock"] = clock
    return RunContext(
        base_tree=base_tree,
        head_tree=head_tree,
        changes=tree_changes(base_tree, head_tree) if changes is None else changes,
        hunks=tree_hunks(base_tree, head_tree) if hunks is None else hunks,
        config=config or Config(),
        sandbox=sandbox or LocalSandbox(),
        seed=seed,
        **extra,
    )


def sample_checks() -> list[dict[str, Any]]:
    """The seven checks of a typical report, one of each status that can appear without a rule."""
    return [
        {
            "id": "diff.units",
            "status": "pass",
            "duration_ms": 12,
            "evidence": {
                "files": 1,
                "units": [
                    {"file": "src/calc.py", "name": "calc.add", "kind": "function", "lines": [1, 4]}
                ],
            },
        },
        {
            "id": "tests.delta",
            "status": "pass",
            "duration_ms": 8100,
            "evidence": {
                "new_failures": [],
                "fixed": ["tests.test_calc::test_add"],
                "flaky": [],
                "added": 3,
                "removed": 0,
            },
        },
        {
            "id": "tests.fail_to_pass",
            "status": "warn",
            "duration_ms": 4100,
            "evidence": {
                "tests": [
                    {"id": "tests.test_calc::test_add", "verdict": "valid"},
                    {"id": "tests.test_calc::test_twice", "verdict": "pre_pass"},
                ],
                "valid": 1,
                "pre_pass": 1,
                "broken": 0,
                "error": 0,
                "unchanged": 0,
                "files": ["tests/test_calc.py"],
            },
        },
        {
            "id": "coverage.changed_lines",
            "status": "warn",
            "duration_ms": 5000,
            "evidence": {
                "percent": 62.5,
                "changed": 8,
                "covered": 5,
                "uncovered": [{"file": "src/calc.py", "lines": [40, 42]}],
            },
        },
        {
            "id": "mutation.changed_lines",
            "status": "warn",
            "duration_ms": 61000,
            "evidence": {
                "candidates": 18,
                "total": 18,
                "killed": 11,
                "survived": 7,
                "timeout": 0,
                "score": 61.1,
                "mutants": [
                    {
                        "file": "src/calc.py",
                        "line": 42,
                        "column": 7,
                        "operator": "cmp:<→<=",
                        "result": "survived",
                    }
                ],
                "survivors": [{"file": "src/calc.py", "line": 42, "operator": "cmp:<→<="}],
            },
        },
        {
            "id": "differential.behaviour",
            "status": "warn",
            "duration_ms": 9000,
            "evidence": {
                "compared": 1,
                "diverged": 1,
                "skipped": 1,
                "units": [
                    {
                        "name": "calc.add",
                        "outcome": "diverged",
                        "diverged": True,
                        "examples": [{"input": "a=0, b=1", "base": "-1", "head": "1"}],
                    },
                    {
                        "name": "calc.twice",
                        "outcome": "skipped",
                        "diverged": False,
                        "examples": [],
                        "reason": "untyped",
                    },
                ],
            },
        },
        {
            "id": "properties.proposed",
            "status": "skipped",
            "duration_ms": 0,
            "evidence": {"reason": "stage disabled"},
        },
    ]


def sample_report(**overrides: Any) -> dict[str, Any]:
    """A complete report that matches `schema/evidence-v1.json`, with its digest set.

    ``overrides`` replace top-level keys before the digest is computed.
    """
    report: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "repo": "octo/calc",
        "pr": 7,
        "base_sha": BASE_SHA,
        "head_sha": HEAD_SHA,
        "tool": {"name": "patch-evidence", "version": "0.1.0", "adapters": {"python": "0.1"}},
        "seed": 1337,
        "sandbox": "none",
        "budget": {"total_minutes": 10, "used_seconds": 88},
        "summary": {
            "status": "warn",
            "headline": (
                "1/2 new tests fail on base and pass on head; tests cover 62.5% of changed lines; "
                "7/18 mutants survived; behaviour changes: 1"
            ),
        },
        "checks": sample_checks(),
        "vouch": {"present": False},
    }
    report.update(overrides)
    report["report_digest"] = report_digest(report)
    return report
