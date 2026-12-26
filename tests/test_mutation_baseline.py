"""`mutation.changed_lines` counts a kill only against what the tests did on the unmutated head."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from patch_evidence import cli
from patch_evidence.adapters.base import CoverageMap, Outcome, RunContext, SuiteRun
from patch_evidence.adapters.python import mutate_run
from patch_evidence.adapters.python.mutate import Mutant
from patch_evidence.sandbox import LocalSandbox
from tests.o9_support import make_ctx, make_repo, make_trees

BASE = "LIMIT = 10\n\n\ndef under(n):\n    return n > LIMIT\n"
HEAD = BASE.replace("n > LIMIT", "n < LIMIT")
WEAK = "from calc import under\n\n\ndef test_runs():\n    under(3)\n"
BROKEN = "from calc import under\n\n\ndef test_always_fails():\n    under(3)\n    assert False\n"
STRONG = "from calc import under\n\n\ndef test_under():\n    assert under(3) is True\n"
FLIPPED = Mutant("calc.py", 5, 11, "cmp", HEAD.replace("n < LIMIT", "n >= LIMIT"))
NO_IMPORT = Mutant("calc.py", 5, 11, "break", HEAD + "\nraise RuntimeError('broken')\n")
NO_NAME = Mutant("calc.py", 5, 11, "break", HEAD.replace("def under", "def over"))
EXITS = Mutant("calc.py", 5, 11, "break", "import os\n\nos._exit(3)\n")


def _run(repo: Path, out: Path) -> tuple[int, dict[str, Any]]:
    code = cli.main(
        ["run", "--path", str(repo), "--base", "main", "--head", "pr", "--out", str(out)]
        + ["--stages", "diff,tests,coverage,mutation", "--sandbox", "none"]
    )
    report = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
    (check,) = [c for c in report["checks"] if c["id"] == "mutation.changed_lines"]
    return code, check


def _ctx(tmp_path: Path, tests: dict[str, str], outcomes: dict[str, Outcome]) -> RunContext:
    files = {"calc.py": BASE, **tests}
    base_tree, head_tree = make_trees(tmp_path, files, {"calc.py": HEAD})
    ctx = make_ctx(base_tree, head_tree, sandbox=LocalSandbox())
    ctx.shared.head_run = SuiteRun(outcomes, ran=True, duration_s=1.0)
    ctx.shared.coverage = CoverageMap(executable={}, covered={})
    return ctx


def test_a_test_that_always_fails_kills_nothing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"calc.py": BASE, "tests/test_calc.py": BROKEN}, {"calc.py": HEAD})
    _, check = _run(repo, tmp_path / "out")
    evidence = check["evidence"]
    assert evidence["total"] > 0
    assert (evidence["killed"], evidence["survived"]) == (0, evidence["total"])
    assert evidence["score"] == 0.0
    assert check["status"] == "warn"


def test_a_failing_test_beside_a_weak_one_does_not_meet_the_threshold(tmp_path: Path) -> None:
    rules = "fail_on:\n  mutation_score_below: 60\n  new_test_failures: false\n"
    files = {"calc.py": BASE, "tests/test_weak.py": WEAK, "tests/test_broken.py": BROKEN}
    repo = make_repo(tmp_path, {**files, ".patch-evidence.yml": rules}, {"calc.py": HEAD})
    code, check = _run(repo, tmp_path / "out")
    assert (code, check["status"], check["evidence"]["score"]) == (1, "fail", 0.0)


def test_a_failing_test_does_not_hide_the_kills_of_a_good_one(tmp_path: Path) -> None:
    files = {"calc.py": BASE, "tests/test_good.py": STRONG, "tests/test_broken.py": BROKEN}
    repo = make_repo(tmp_path, files, {"calc.py": HEAD})
    _, check = _run(repo, tmp_path / "out")
    results = {m["operator"]: m["result"] for m in check["evidence"]["mutants"]}
    assert check["evidence"]["killed"] > 0
    assert "survived" in results.values()  # `<=` gives the same answer for 3


@pytest.mark.parametrize(
    ("baseline", "expected"),
    [("pass", "killed"), ("fail", "survived"), ("error", "survived"), ("skip", "survived")],
)
def test_only_a_test_that_passed_before_can_kill(
    tmp_path: Path, baseline: Outcome, expected: str
) -> None:
    ctx = _ctx(tmp_path, {"test_calc.py": STRONG}, {"test_calc::test_under": baseline})
    result = mutate_run.run_mutant(ctx, FLIPPED, ["test_calc.py::test_under"], 60.0)
    assert result == expected


@pytest.mark.parametrize("mutant", [NO_IMPORT, NO_NAME], ids=["import raises", "name is gone"])
@pytest.mark.parametrize("folder", ["", "tests/"])
def test_a_mutant_that_breaks_collection_is_killed(
    tmp_path: Path, folder: str, mutant: Mutant
) -> None:
    file = f"{folder}test_calc.py"
    ctx = _ctx(
        tmp_path, {file: STRONG}, {f"{folder.replace('/', '.')}test_calc::test_under": "pass"}
    )
    assert mutate_run.run_mutant(ctx, mutant, [f"{file}::test_under"], 60.0) == "killed"


def test_a_mutant_that_breaks_a_class_body_is_killed(tmp_path: Path) -> None:
    test = (
        "import calc\n\n\nclass TestUnder:\n    def test_one(self):\n        assert calc.under(3)\n"
    )
    ctx = _ctx(tmp_path, {"test_calc.py": test}, {"test_calc.TestUnder::test_one": "pass"})
    node = "test_calc.py::TestUnder::test_one"
    assert mutate_run.run_mutant(ctx, NO_IMPORT, [node], 60.0) == "killed"


def test_broken_collection_kills_nothing_when_no_test_there_passed(tmp_path: Path) -> None:
    outcomes: dict[str, Outcome] = {
        "test_calc::test_under": "fail",
        # A neighbour whose name only starts the same way is another module.
        "test_calc_more::test_other": "pass",
    }
    ctx = _ctx(tmp_path, {"test_calc.py": STRONG}, outcomes)
    node = "test_calc.py::test_under"
    assert mutate_run.run_mutant(ctx, NO_IMPORT, [node], 60.0) == "survived"


@pytest.mark.parametrize("conftest", [False, True], ids=["exits", "conftest cannot be imported"])
def test_a_mutant_that_stops_pytest_before_it_reports_is_killed(
    tmp_path: Path, conftest: bool
) -> None:
    tests = {"test_calc.py": STRONG} | ({"conftest.py": "import calc\n"} if conftest else {})
    ctx = _ctx(tmp_path, tests, {"test_calc::test_under": "pass"})
    mutant = NO_IMPORT if conftest else EXITS
    assert mutate_run.run_mutant(ctx, mutant, ["test_calc.py::test_under"], 60.0) == "killed"


def test_a_run_that_reports_nothing_kills_nothing_without_a_passing_baseline(
    tmp_path: Path,
) -> None:
    ctx = _ctx(tmp_path, {"test_calc.py": STRONG}, {"test_calc::test_under": "fail"})
    node = "test_calc.py::test_under"
    assert mutate_run.run_mutant(ctx, EXITS, [node], 60.0) == "survived"
    ctx.shared.head_run = None
    assert mutate_run.run_mutant(ctx, EXITS, [node], 60.0) == "survived"


def test_a_run_that_cannot_start_is_an_error_not_a_kill(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, {"test_calc.py": STRONG}, {"test_calc::test_under": "pass"})
    # A file sits where the result folder goes, so the test command is never started.
    (ctx.head_tree / ".patch-evidence").write_text("in the way", encoding="utf-8")
    with pytest.raises(RuntimeError, match="could not start"):
        mutate_run.run_mutant(ctx, FLIPPED, ["test_calc.py::test_under"], 60.0)
    assert (ctx.head_tree / "calc.py").read_text(encoding="utf-8") == HEAD
