"""`coverage.changed_lines`: how many changed executable lines head's tests run."""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import coverage as coverage_py
from coverage.python import PythonFileReporter

from patch_evidence import treefs
from patch_evidence.adapters.base import CoverageMap, RunContext, source_files, time_left
from patch_evidence.adapters.python.tests import run_suite
from patch_evidence.report.model import CheckResult, Status, clip
from patch_evidence.workspace import Hunk

CHECK_ID = "coverage.changed_lines"
PLUGIN = "patch_evidence.adapters.python.covplugin"
DATA_FILE_ENV = "PATCH_EVIDENCE_COVERAGE_FILE"
MAX_RANGES = 50
DATA_DIR = ".patch-evidence-coverage"
DATA_FILE = f"{DATA_DIR}/coverage.db"


def ranges(lines: Iterable[int]) -> list[list[int]]:
    runs: list[list[int]] = []
    for line in sorted(set(lines)):
        if runs and line == runs[-1][1] + 1:
            runs[-1][1] = line
        else:
            runs.append([line, line])
    return runs


def _recorded(tree: Path, rel: str) -> dict[str, dict[int, set[str]]] | None:
    """``{resolved path: {line: contexts}}`` from the data file ``tree/rel``, or None when it is
    unusable.

    Analysed code can still be changing the tree, so the file is copied out through `treefs`
    (no link followed, regular files only) and the copy is what coverage.py opens.
    """
    found: dict[str, dict[int, set[str]]] = {}
    with tempfile.TemporaryDirectory(prefix="patch-evidence-cov-") as private:
        copy = Path(private) / "coverage.db"
        try:
            treefs.copy_out(tree, rel, copy)
        except OSError:
            return None
        if not _read_data(copy, found):
            return None
    return found


def _read_data(data_file: Path, found: dict[str, dict[int, set[str]]]) -> bool:
    try:
        data = coverage_py.CoverageData(basename=str(data_file))
        data.read()
        for measured in data.measured_files():
            if not os.path.isabs(measured):
                continue
            lines = found.setdefault(os.path.realpath(measured), {})
            for line, contexts in data.contexts_by_lineno(measured).items():
                lines.setdefault(line, set()).update(contexts)
    except Exception:  # noqa: BLE001 - the file is untrusted; any failure means no data
        return False
    return True


def _read_map(
    tree: Path, src: Sequence[str], recorded: Mapping[str, Mapping[int, set[str]]]
) -> CoverageMap:
    analyser = coverage_py.Coverage(data_file=None, config_file=False)
    executable: dict[str, frozenset[int]] = {}
    covered: dict[str, Mapping[int, frozenset[str]]] = {}
    root = os.path.realpath(tree)
    # coverage.py reads a source file by its path, following links: it is given a private copy,
    # read from the tree through `treefs`, and the tests' records are looked up under the path
    # the file had in the tree.
    with tempfile.TemporaryDirectory(prefix="patch-evidence-src-") as private:
        for index, file in enumerate(source_files(tree, src)):
            measured = os.path.join(root, *file.split("/"))
            ran: dict[int, set[str]] = {}
            try:
                copy = os.path.join(private, f"{index}.py")
                treefs.copy_out(tree, file, Path(copy))
                statements = frozenset(analyser.analysis2(copy)[1])
                reporter = PythonFileReporter(copy, analyser)
                # A statement over several lines is counted at its first line.
                for line, contexts in recorded.get(measured, {}).items():
                    for first in reporter.translate_lines([line]):
                        if first in statements:
                            ran.setdefault(first, set()).update(contexts)
            except Exception:  # noqa: BLE001 - a file coverage.py cannot parse, or not a file
                statements, ran = frozenset[int](), {}
            executable[file] = statements
            covered[file] = {line: frozenset(names - {""}) for line, names in ran.items()}
    return CoverageMap(executable=executable, covered=covered)


def measure(ctx: RunContext) -> CoverageMap | None:
    tree = ctx.head_tree.absolute()
    data_file = tree / DATA_FILE
    # Analysed code can change the tree at any time: the folder is removed, made and read only
    # through `treefs`, which follows no link.
    try:
        treefs.remove(tree, DATA_DIR)
        treefs.makedirs(tree, DATA_DIR)
    except OSError:
        return None
    try:
        run = run_suite(
            ctx.head_tree,
            ctx.config,
            ctx.sandbox,
            timeout=min(ctx.config.test_timeout_s, time_left(ctx)),
            extra_args=["-p", PLUGIN],
            extra_env={DATA_FILE_ENV: str(data_file)},
        )
        recorded = _recorded(tree, DATA_FILE) if run.ran else None
        if recorded is None:
            return None
        return _read_map(ctx.head_tree, ctx.config.src, recorded)
    finally:
        with contextlib.suppress(OSError):
            treefs.remove(tree, DATA_DIR)


def summarise(
    coverage: CoverageMap,
    hunks: Mapping[str, Sequence[Hunk]],
    threshold: float | None = None,
) -> CheckResult:
    changed = 0
    covered = 0
    uncovered: list[dict[str, object]] = []
    for file in sorted(hunks.keys() & coverage.executable.keys()):
        lines = {
            line
            for line in coverage.executable[file]
            if any(h.start <= line < h.start + h.count for h in hunks[file])
        }
        missed = lines - coverage.covered.get(file, {}).keys()
        changed += len(lines)
        covered += len(lines) - len(missed)
        uncovered.extend({"file": clip(file), "lines": run} for run in ranges(missed))

    evidence: dict[str, object] = {
        "changed": changed,
        "covered": covered,
        "uncovered": uncovered[:MAX_RANGES],
    }
    if changed == 0:
        evidence["reason"] = "no changed executable lines"
        return CheckResult(CHECK_ID, "skipped", evidence)
    percent = round(100 * covered / changed, 1)
    evidence["percent"] = percent
    if len(uncovered) > MAX_RANGES:
        evidence["truncated"] = True
    status: Status = "warn" if uncovered else "pass"
    if threshold is not None and percent < threshold:
        status = "fail"
        evidence["fail_on"] = ["changed_line_coverage_below"]
    return CheckResult(CHECK_ID, status, evidence)


def stage(ctx: RunContext) -> CheckResult:
    if ctx.shared.head_run is None:
        return CheckResult(CHECK_ID, "skipped", {"reason": "tests stage did not run"})
    found = measure(ctx)
    if found is None:
        if time_left(ctx) <= 0:
            return CheckResult(CHECK_ID, "skipped", {"reason": "budget"})
        return CheckResult(CHECK_ID, "error", {"reason": "coverage run gave no data"})
    ctx.shared.coverage = found
    return summarise(found, ctx.hunks, ctx.config.fail_on.changed_line_coverage_below)
