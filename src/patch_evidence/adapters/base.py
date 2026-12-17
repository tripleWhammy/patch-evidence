"""What every language adapter shares: the data stages exchange and the adapter protocol (FR-12)."""

from __future__ import annotations

import importlib
import math
import posixpath
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, cast

from patch_evidence import treefs
from patch_evidence.config import Config
from patch_evidence.report.model import CheckResult
from patch_evidence.sandbox import Sandbox
from patch_evidence.workspace import Hunk

Outcome = Literal["pass", "fail", "error", "skip"]

STAGE_CHECKS: Mapping[str, tuple[str, ...]] = {
    "diff": ("diff.units",),
    "tests": ("tests.delta", "tests.fail_to_pass"),
    "coverage": ("coverage.changed_lines",),
    "mutation": ("mutation.changed_lines",),
    "differential": ("differential.behaviour",),
    "properties": ("properties.proposed",),
}


@dataclass(frozen=True)
class Unit:
    """A changed function or method on head."""

    file: str  # repository-relative POSIX path
    module: str  # dotted module path under its source root, for example "pkg.calc"
    name: str  # name inside the module: "add" or "Parser.parse"
    kind: Literal["function", "method"]
    start: int  # first line, decorators included
    end: int  # last line, inclusive
    public: bool


@dataclass(frozen=True)
class SuiteRun:
    """One run of the test command. ``outcomes`` is keyed by the junit id ``classname::name``."""

    outcomes: Mapping[str, Outcome]
    ran: bool  # False when the command produced no readable result file
    duration_s: float = 0.0
    reason: str = ""  # why it did not run: "timeout", "install failed", "no result file"


@dataclass(frozen=True)
class CoverageMap:
    """Head's coverage. ``covered[file]`` has a key for every line that ran; its value is the
    pytest node ids of the tests that ran it, empty for a line that ran only at import time."""

    executable: Mapping[str, frozenset[int]]
    covered: Mapping[str, Mapping[int, frozenset[str]]]


@dataclass
class Shared:
    """What earlier stages leave for later ones. ``None`` means the stage did not run."""

    units: list[Unit] | None = None
    base_run: SuiteRun | None = None
    head_run: SuiteRun | None = None
    coverage: CoverageMap | None = None
    installed: bool = False


@dataclass(frozen=True)
class RunContext:
    base_tree: Path
    head_tree: Path
    changes: Sequence[tuple[str, str]]
    hunks: Mapping[str, Sequence[Hunk]]
    config: Config
    sandbox: Sandbox
    seed: int = 1337
    deadline: float = math.inf  # the ``clock()`` value at which the budget ends
    clock: Callable[[], float] = time.monotonic
    shared: Shared = field(default_factory=Shared)


StageFn = Callable[[RunContext], CheckResult]


class LanguageAdapter(Protocol):
    name: str
    version: str

    def check(self, check_id: str) -> StageFn | None: ...


def time_left(ctx: RunContext) -> float:
    return ctx.deadline - ctx.clock()


def _root_parts(root: str) -> tuple[str, ...] | None:
    """The folder names of a source root below the tree, or None when it cannot be one."""
    if not root or root.startswith("/") or "\x00" in root:
        return None
    norm = posixpath.normpath(root.rstrip("/") or root)
    if norm == ".":
        return ()
    parts = tuple(norm.split("/"))
    if ".." in parts:
        return None
    return parts


def _skipped_dir(name: str) -> bool:
    return name in ("tests", "test", "__pycache__") or name.startswith(".")


def source_files(tree: Path, src: Sequence[str]) -> list[str]:
    from patch_evidence.adapters.python.fail_to_pass import is_test_file

    found: set[str] = set()
    for root in src:
        parts = _root_parts(root)
        if parts is None or any(_skipped_dir(part) for part in parts):
            continue
        try:
            # Analysed code can change the tree: a link anywhere on the way is not followed.
            for where, dirs, files in treefs.walk(tree, "/".join(parts) or "."):
                dirs[:] = [d for d in dirs if not _skipped_dir(d)]
                for name in files:
                    if not name.endswith(".py") or name.startswith(".") or name == "conftest.py":
                        continue
                    rel = name if where == "." else f"{where}/{name}"
                    if is_test_file(rel):
                        continue
                    found.add(rel)
        except OSError:
            continue  # the root is missing, not a folder, or reached through a link
    return sorted(found)


def module_name(file: str, src: Sequence[str]) -> str:
    best = ""
    for root in src:
        clean = root.rstrip("/") if root != "/" else root
        if clean in ("", "."):
            continue
        if file.startswith(clean + "/") and len(clean) > len(best):
            best = clean
    rest = file[len(best) + 1 :] if best else file
    rest = rest.removeprefix("src/")
    rest = rest.removesuffix(".py")
    parts = rest.split("/")
    if len(parts) > 1 and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class _PythonAdapter:
    def __init__(self) -> None:
        from patch_evidence.adapters import python as pkg

        self.name: str = pkg.NAME
        self.version: str = pkg.VERSION
        self._checks: Mapping[str, str] = pkg.CHECKS

    def check(self, check_id: str) -> StageFn | None:
        if not isinstance(check_id, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"check id must be a string, got {type(check_id).__name__}")
        target = self._checks.get(check_id)
        if target is None:
            return None
        module_path, _, func_name = target.partition(":")
        try:
            func = getattr(importlib.import_module(module_path), func_name)
        except Exception:  # noqa: BLE001 - any load failure means no such stage
            return None
        if not callable(func):
            return None
        return cast(StageFn, func)


def get_adapter(language: str) -> LanguageAdapter:
    if language != "python":
        raise ValueError(f"unsupported language: {language}")
    return _PythonAdapter()
