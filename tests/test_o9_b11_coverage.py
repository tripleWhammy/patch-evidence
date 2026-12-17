"""Bead B11, `coverage.changed_lines`."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import coverage as coverage_py
import pytest

from patch_evidence.adapters.base import CoverageMap, SuiteRun
from patch_evidence.adapters.python import coverage as cov
from patch_evidence.config import Config, FailOn
from patch_evidence.sandbox import RunResult
from patch_evidence.workspace import Hunk
from tests.o9_support import FakeSandbox, make_ctx, make_trees

BASE_CALC = "def add(a, b):\n    return a + b\n"
HEAD_CALC = (
    "def add(a, b):\n"
    "    total = a + b\n"
    "    return total\n"
    "\n\n"
    "def untested(a):\n"  # line 6
    "    if a:\n"
    "        return 1\n"
    "    return 0\n"
)
TESTS = (
    "from calc import add\n\n\n"
    "def test_add():\n    assert add(2, 3) == 5\n\n\n"
    "def test_nothing():\n    assert True\n"  # line 9 is the body
)
TEST_FILE = "tests/test_calc.py"
T_ADD = f"{TEST_FILE}::test_add"
T_NOTHING = f"{TEST_FILE}::test_nothing"
FILES = {"calc.py": BASE_CALC, "unused.py": "X = 1\n", TEST_FILE: TESTS}
CALC_HUNKS = {"calc.py": [Hunk(start=2, count=8)]}
JUNIT_FLAG = "--junitxml="
JUNIT = '<testsuites><testsuite><testcase classname="tests.test_calc" name="test_add"/>'
HEAD_RAN = SuiteRun(outcomes={}, ran=True)
NONE: frozenset[str] = frozenset()
Recorded = Mapping[str, Mapping[str, Sequence[int]]]


def ids(*names: str) -> frozenset[str]:
    return frozenset(names)


def coverage_map(
    executable: Mapping[str, Sequence[int]], covered: Mapping[str, Mapping[int, frozenset[str]]]
) -> CoverageMap:
    return CoverageMap(
        executable={file: frozenset(lines) for file, lines in executable.items()}, covered=covered
    )


class CoverageSandbox(FakeSandbox):
    """Runs nothing. Each command leaves a JUnit file and, when ``recorded`` is given, a coverage
    data file holding ``{context: {absolute file: lines}}`` where the command was told to."""

    def __init__(self, recorded: Recorded | None = None, *, junit: bool = True) -> None:
        super().__init__(self._result)
        self._recorded = recorded
        self._junit = junit
        self.folder_at_start: list[list[str]] = []

    def _result(self, argv: Sequence[str]) -> RunResult:
        data_file = Path(self.calls[-1]["env"][cov.DATA_FILE_ENV])
        self.folder_at_start.append(sorted(p.name for p in data_file.parent.iterdir()))
        if self._junit:
            (target,) = [Path(a[len(JUNIT_FLAG) :]) for a in argv if a.startswith(JUNIT_FLAG)]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(JUNIT + "</testsuite></testsuites>", encoding="utf-8")
        if self._recorded is not None:
            data = coverage_py.CoverageData(basename=str(data_file))
            for context, lines in self._recorded.items():
                data.set_context(context)
                data.add_lines({file: list(numbers) for file, numbers in lines.items()})
            data.write()
        return RunResult(returncode=1, stdout="", stderr="", duration_s=2.0)


def head_trees(tmp_path: Path) -> tuple[Path, Path]:
    return make_trees(tmp_path, FILES, {"calc.py": HEAD_CALC})


def recorded_for(head_tree: Path) -> Recorded:
    calc = str((head_tree / "calc.py").resolve())
    test_file = str((head_tree / TEST_FILE).resolve())
    return {
        "": {calc: [1, 6], test_file: [1, 4, 8], "/usr/lib/python3/somewhere/lib.py": [1, 2]},
        T_ADD: {calc: [2, 3], test_file: [5]},
        T_NOTHING: {calc: [2], test_file: [9]},
    }


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([3, 4, 5, 9], [[3, 5], [9, 9]]),
        ([5, 3, 4, 9, 4], [[3, 5], [9, 9]]),
        ([7], [[7, 7]]),
        ([1, 3, 5], [[1, 1], [3, 3], [5, 5]]),
        (frozenset(range(10, 21)), [[10, 20]]),
        ([], []),
    ],
)
def test_o9_b11_ranges(lines: Any, expected: list[list[int]]) -> None:
    assert cov.ranges(lines) == expected


def test_o9_b11_summarise_six_of_ten_changed_lines_is_sixty_percent_with_ranges() -> None:
    # `def grade` on line 5 with a body on 6-12, `def shout` on line 15 with a body on line 16:
    # two tests run lines 6-9; both `def` lines ran at import only and still count as covered.
    both, a, b = ids("t::a", "t::b"), ids("t::a"), ids("t::b")
    coverage = coverage_map(
        {"calc.py": [1, 2, 5, 6, 7, 8, 9, 10, 11, 12, 15, 16]},
        {"calc.py": {1: NONE, 5: NONE, 6: both, 7: a, 8: b, 9: b, 15: NONE}},
    )
    result = cov.summarise(coverage, {"calc.py": [Hunk(start=3, count=14)]})
    assert (result.id, result.status) == ("coverage.changed_lines", "warn")
    assert result.evidence == {
        "percent": 60.0,
        "changed": 10,
        "covered": 6,
        "uncovered": [
            {"file": "calc.py", "lines": [10, 12]},
            {"file": "calc.py", "lines": [16, 16]},
        ],
    }


def test_o9_b11_summarise_a_line_run_only_outside_tests_counts_as_covered() -> None:
    coverage = coverage_map({"calc.py": [1, 2]}, {"calc.py": {1: NONE, 2: ids("t::a")}})
    result = cov.summarise(coverage, {"calc.py": [Hunk(start=1, count=2)]}, threshold=100.0)
    assert result.status == "pass"
    assert result.evidence == {"percent": 100.0, "changed": 2, "covered": 2, "uncovered": []}


def test_o9_b11_summarise_counts_only_changed_executable_lines_of_source_files() -> None:
    coverage = coverage_map(
        {"a.py": [1, 2, 3, 4, 8, 9], "b.py": [1, 2], "c.py": [5]},
        {"a.py": {1: ids("t::a"), 3: ids("t::a")}, "b.py": {}},
    )
    hunks = {
        "a.py": [Hunk(start=2, count=2), Hunk(start=5, count=0), Hunk(start=6, count=3)],
        "tests/test_a.py": [Hunk(start=1, count=50)],
        "README.md": [Hunk(start=1, count=3)],
        "c.py": [Hunk(start=5, count=1)],  # a source file the data has no entry for
    }
    result = cov.summarise(coverage, hunks)
    assert result.status == "warn"
    assert result.evidence == {
        "percent": 25.0,
        "changed": 4,
        "covered": 1,
        "uncovered": [
            {"file": "a.py", "lines": [2, 2]},
            {"file": "a.py", "lines": [8, 8]},
            {"file": "c.py", "lines": [5, 5]},
        ],
    }


@pytest.mark.parametrize(
    ("covered_lines", "threshold", "status", "percent"),
    [
        ([1, 2], None, "warn", 66.7),
        ([1, 2], 66.7, "warn", 66.7),  # the rounded figure is compared: 66.7 is not below 66.7
        ([1, 2], 66.8, "fail", 66.7),
        ([1], 0.0, "warn", 33.3),
        ([], 0.1, "fail", 0.0),
        ([1, 2, 3], None, "pass", 100.0),
        ([1, 2, 3], 100.0, "pass", 100.0),
    ],
)
def test_o9_b11_summarise_status_follows_the_threshold(
    covered_lines: list[int], threshold: float | None, status: str, percent: float
) -> None:
    coverage = coverage_map(
        {"calc.py": [1, 2, 3]}, {"calc.py": dict.fromkeys(covered_lines, ids("t::a"))}
    )
    result = cov.summarise(coverage, {"calc.py": [Hunk(start=1, count=3)]}, threshold)
    assert result.status == status
    assert result.evidence["percent"] == percent
    expected = ["changed_line_coverage_below"] if status == "fail" else None
    assert result.evidence.get("fail_on") == expected


@pytest.mark.parametrize(
    "hunks",
    [
        {},
        {"calc.py": []},
        {"calc.py": [Hunk(start=0, count=0), Hunk(start=2, count=0)]},
        {"calc.py": [Hunk(start=4, count=2), Hunk(start=900, count=5)]},
        {"README.md": [Hunk(start=1, count=3)], "tests/test_calc.py": [Hunk(start=1, count=3)]},
    ],
)
def test_o9_b11_summarise_without_changed_executable_lines_is_skipped(
    hunks: dict[str, list[Hunk]],
) -> None:
    coverage = coverage_map({"calc.py": [1, 2, 3]}, {"calc.py": {1: NONE}})
    result = cov.summarise(coverage, hunks, threshold=90.0)
    assert (result.id, result.status) == ("coverage.changed_lines", "skipped")
    assert result.evidence == {
        "changed": 0,
        "covered": 0,
        "uncovered": [],
        "reason": "no changed executable lines",
    }


def test_o9_b11_summarise_sorts_files_and_caps_the_ranges() -> None:
    odd = list(range(1, 2 * cov.MAX_RANGES + 20, 2))  # every other line: one range per line
    coverage = coverage_map({"z.py": odd, "a.py": [1, 2, 3]}, {"z.py": {}, "a.py": {2: NONE}})
    hunks = {"z.py": [Hunk(start=1, count=500)], "a.py": [Hunk(start=1, count=3)]}
    result = cov.summarise(coverage, hunks)
    uncovered: Any = result.evidence["uncovered"]
    assert len(uncovered) == cov.MAX_RANGES
    assert uncovered[:3] == [
        {"file": "a.py", "lines": [1, 1]},
        {"file": "a.py", "lines": [3, 3]},
        {"file": "z.py", "lines": [1, 1]},
    ]
    assert result.evidence["truncated"] is True
    assert (result.evidence["changed"], result.evidence["covered"]) == (len(odd) + 3, 1)


def test_o9_b11_stage_needs_the_tests_stage(tmp_path: Path) -> None:
    base_tree, head_tree = head_trees(tmp_path)
    sandbox = FakeSandbox()
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    result = cov.stage(ctx)
    assert (result.id, result.status) == ("coverage.changed_lines", "skipped")
    assert result.evidence == {"reason": "tests stage did not run"}
    assert sandbox.calls == []
    assert ctx.shared.coverage is None


def test_o9_b11_measure_runs_the_head_suite_once_under_the_plugin(tmp_path: Path) -> None:
    base_tree, head_tree = head_trees(tmp_path)
    leftover = head_tree / ".patch-evidence-coverage"
    leftover.mkdir()
    (leftover / "left-by-a-crashed-run").write_text("x", encoding="utf-8")
    sandbox = CoverageSandbox(recorded=None)
    ctx = make_ctx(base_tree, head_tree, config=Config(test_timeout_s=55.0), sandbox=sandbox)
    assert cov.measure(ctx) is None  # the run left no data
    (call,) = sandbox.calls
    assert (call["cwd"], call["timeout"]) == (head_tree, 55.0)
    assert call["argv"][-2:] == ["-p", cov.PLUGIN]
    assert cov.PLUGIN == "patch_evidence.adapters.python.covplugin"
    data_file = Path(call["env"][cov.DATA_FILE_ENV])
    assert data_file.is_absolute()
    assert data_file.relative_to(head_tree).parts[0] == ".patch-evidence-coverage"
    assert sandbox.folder_at_start == [[]]  # created, and emptied of what a crash left
    assert not leftover.exists()


def test_o9_b11_measure_maps_recorded_lines_to_the_tests_that_ran_them(tmp_path: Path) -> None:
    base_tree, head_tree = head_trees(tmp_path)
    sandbox = CoverageSandbox(recorded_for(head_tree))
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    found = cov.measure(ctx)
    assert found is not None
    assert dict(found.executable) == {
        "calc.py": frozenset({1, 2, 3, 6, 7, 8, 9}),
        "unused.py": frozenset({1}),
    }
    assert {file: dict(lines) for file, lines in found.covered.items()} == {
        "calc.py": {1: NONE, 2: ids(T_ADD, T_NOTHING), 3: ids(T_ADD), 6: NONE},
        "unused.py": {},
    }
    assert not (head_tree / ".patch-evidence-coverage").exists()
    assert len(sandbox.calls) == 1


def test_o9_b11_stage_keeps_the_map_and_summarises_the_changed_lines(tmp_path: Path) -> None:
    base_tree, head_tree = head_trees(tmp_path)
    sandbox = CoverageSandbox(recorded_for(head_tree))
    config = Config(fail_on=FailOn(changed_line_coverage_below=80.0))
    ctx = make_ctx(base_tree, head_tree, config=config, sandbox=sandbox, hunks=CALC_HUNKS)
    ctx.shared.head_run = HEAD_RAN
    result = cov.stage(ctx)
    assert (result.id, result.status) == ("coverage.changed_lines", "fail")
    assert result.evidence == {
        "percent": 50.0,
        "changed": 6,
        "covered": 3,
        "uncovered": [{"file": "calc.py", "lines": [7, 9]}],
        "fail_on": ["changed_line_coverage_below"],
    }
    assert ctx.shared.coverage is not None
    assert ctx.shared.coverage.covered["calc.py"][3] == ids(T_ADD)


@pytest.mark.parametrize(
    ("deadline", "status", "reason"),
    [(None, "error", "coverage run gave no data"), (0.0, "skipped", "budget")],
)
def test_o9_b11_stage_without_data_is_an_error_or_a_spent_budget(
    tmp_path: Path, deadline: float | None, status: str, reason: str
) -> None:
    base_tree, head_tree = head_trees(tmp_path)
    for sandbox in (CoverageSandbox(recorded=None), CoverageSandbox(junit=False)):
        ctx = make_ctx(base_tree, head_tree, sandbox=sandbox, deadline=deadline, clock=lambda: 1.0)
        ctx.shared.head_run = HEAD_RAN
        result = cov.stage(ctx)
        assert (result.id, result.status) == ("coverage.changed_lines", status)
        assert result.evidence == {"reason": reason}
        assert ctx.shared.coverage is None


def test_o9_b11_plugin_records_each_test_under_its_node_id_only_when_asked(tmp_path: Path) -> None:
    _, tree = head_trees(tmp_path)
    data_file = tmp_path / "data" / "coverage.db"
    data_file.parent.mkdir()
    before = sorted(p.relative_to(tree).as_posix() for p in tree.rglob("*"))
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(tree), os.environ.get("PYTHONPATH")])),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.pop(cov.DATA_FILE_ENV, None)
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", cov.PLUGIN]

    idle = subprocess.run(argv, cwd=tree, env=env, capture_output=True, text=True, check=False)
    assert idle.returncode == 0, idle.stdout + idle.stderr
    assert sorted(p.relative_to(tree).as_posix() for p in tree.rglob("*")) == before
    assert list(data_file.parent.iterdir()) == []

    asked = {**env, cov.DATA_FILE_ENV: str(data_file)}
    done = subprocess.run(argv, cwd=tree, env=asked, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert data_file.is_file()
    data = coverage_py.CoverageData(basename=str(data_file))
    data.read()
    in_calc = data.contexts_by_lineno(os.path.realpath(tree / "calc.py"))
    assert {line: set(names) for line, names in in_calc.items()} == {
        1: {""},
        6: {""},
        2: {T_ADD},
        3: {T_ADD},
    }
    in_tests = data.contexts_by_lineno(os.path.realpath(tree / TEST_FILE))
    assert set(in_tests[9]) == {T_NOTHING}


def test_o9_b11_plugin_sees_modules_a_conftest_imports(tmp_path: Path) -> None:
    _, tree = head_trees(tmp_path)
    (tree / "conftest.py").write_text("import calc  # noqa: F401\n", encoding="utf-8")
    data_file = tmp_path / "data" / "coverage.db"
    data_file.parent.mkdir()
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(tree), os.environ.get("PYTHONPATH")])),
        "PYTHONDONTWRITEBYTECODE": "1",
        cov.DATA_FILE_ENV: str(data_file),
    }
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", cov.PLUGIN]

    done = subprocess.run(argv, cwd=tree, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    data = coverage_py.CoverageData(basename=str(data_file))
    data.read()
    in_calc = data.contexts_by_lineno(os.path.realpath(tree / "calc.py"))
    assert set(in_calc.get(1, ())) == {""}
    assert set(in_calc.get(6, ())) == {""}


def test_o9_b11_stage_real_run_covers_changed_lines_per_test(tmp_path: Path) -> None:
    base_tree, head_tree = head_trees(tmp_path)
    ctx = make_ctx(base_tree, head_tree, hunks=CALC_HUNKS)
    ctx.shared.head_run = HEAD_RAN
    result = cov.stage(ctx)
    assert result.id == "coverage.changed_lines"
    assert result.evidence == {
        "percent": 50.0,
        "changed": 6,
        "covered": 3,
        "uncovered": [{"file": "calc.py", "lines": [7, 9]}],
    }
    assert result.status == "warn"
    found = ctx.shared.coverage
    assert found is not None
    assert dict(found.executable) == {
        "calc.py": frozenset({1, 2, 3, 6, 7, 8, 9}),
        "unused.py": frozenset({1}),
    }
    assert {file: dict(lines) for file, lines in found.covered.items()} == {
        "calc.py": {1: NONE, 2: ids(T_ADD), 3: ids(T_ADD), 6: NONE},
        "unused.py": {},
    }
    assert not (head_tree / ".patch-evidence-coverage").exists()
