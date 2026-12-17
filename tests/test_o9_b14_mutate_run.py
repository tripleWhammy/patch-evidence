"""Bead B14, running mutants (`mutation.changed_lines`)."""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

import pytest

from patch_evidence import cli
from patch_evidence.adapters.base import CoverageMap, RunContext, SuiteRun
from patch_evidence.adapters.python import mutate, mutate_run
from patch_evidence.adapters.python.mutate import Mutant
from patch_evidence.adapters.python.mutate_run import MutantResult
from patch_evidence.config import Budget, Config, FailOn
from patch_evidence.report.model import CheckResult
from patch_evidence.sandbox import LocalSandbox, RunResult, SandboxError
from tests.o9_support import FakeSandbox, make_ctx, make_repo, make_trees

LE = "cmp:<\u2192<="
BASE_CALC = (
    "def is_below(a, b):\n    if a > b:\n        return 1\n    return False\n\n\n"
    "def keep(x):\n    return x + 1\n"
)
HEAD_CALC = BASE_CALC.replace("a > b", "a < b").replace("return 1", "return True")
TEST_CALC = (
    "from calc import is_below\n\n\n"
    "def test_below():\n    assert is_below(1, 2) is True\n    assert not is_below(3, 2)\n"
)
NODE = "tests/test_calc.py::test_below"
JUNIT_ID = "tests.test_calc::test_below"
MUTANT = Mutant("calc.py", 2, 9, LE, HEAD_CALC.replace("a < b", "a <= b"))
# The three mutants of the changed lines 2 and 3 of HEAD_CALC, in order.
KEYS = [(2, 9, LE), (3, 8, "ret:x\u2192None"), (3, 15, "bool:True\u2192False")]

Answer = str | RunResult | None


class FakePytest:
    """Answers each sandbox run as pytest would: it writes the junit file named in the argv.

    ``answer`` gets the text of `calc.py` at the time of the run and returns an outcome for the
    one test, a ready `RunResult`, or `None` for a run that leaves no result file.
    """

    def __init__(self, tree: Path, answer: Callable[[str], Answer]) -> None:
        self.tree = tree
        self.answer = answer
        self.sources: list[bytes] = []

    def __call__(self, argv: Sequence[str]) -> RunResult:
        raw = (self.tree / "calc.py").read_bytes()
        self.sources.append(raw)
        answer = self.answer(raw.decode("utf-8"))
        if isinstance(answer, RunResult):
            return answer
        if answer is None:
            return RunResult(returncode=3, stdout="", stderr="boom", duration_s=0.1)
        (target,) = [arg.split("=", 1)[1] for arg in argv if arg.startswith("--junitxml=")]
        inner = {"pass": "", "fail": '<failure message="no"/>', "error": '<error message="no"/>'}
        classname, name = JUNIT_ID.split("::")
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(
            '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">'
            f'<testcase classname="{classname}" name="{name}">{inner[answer]}</testcase>'
            "</testsuite></testsuites>",
            encoding="utf-8",
        )
        return RunResult(returncode=0 if answer == "pass" else 1, stdout="", stderr="")


def _ctx(
    tmp_path: Path,
    answer: Callable[[str], Answer],
    *,
    covered: dict[int, frozenset[str]] | None = None,
    config: Config | None = None,
    duration_s: float = 7.0,
    **extra: Any,
) -> tuple[RunContext, FakeSandbox, FakePytest]:
    """Trees whose head changes lines 2 and 3 of `calc.py`, a scripted sandbox, and the results
    the tests and coverage stages would have left."""
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BASE_CALC, "tests/test_calc.py": TEST_CALC}, {"calc.py": HEAD_CALC}
    )
    fake = FakePytest(head_tree, answer)
    sandbox = FakeSandbox(fake)
    ctx = make_ctx(base_tree, head_tree, config=config, sandbox=sandbox, **extra)
    lines = {2: frozenset({NODE}), 3: frozenset({NODE})} if covered is None else covered
    ctx.shared.head_run = SuiteRun({JUNIT_ID: "pass"}, ran=True, duration_s=duration_s)
    ctx.shared.coverage = CoverageMap(
        executable={"calc.py": frozenset({1, 2, 3, 4, 7, 8})}, covered={"calc.py": lines}
    )
    return ctx, sandbox, fake


def _only_le_survives(source: str) -> str:
    return "pass" if "a <= b" in source else "fail"


def _evidence(result: CheckResult) -> dict[str, Any]:
    assert result.id == "mutation.changed_lines"
    return dict(result.evidence)


def _keys(evidence: dict[str, Any]) -> list[tuple[int, int, str]]:
    return [(m["line"], m["column"], m["operator"]) for m in evidence["mutants"]]


def _outcomes(evidence: dict[str, Any]) -> list[str]:
    return [m["result"] for m in evidence["mutants"]]


@pytest.mark.parametrize(
    ("covering", "expected"),
    [(0.0, 10.0), (2.0, 10.0), (10 / 3, 10.0), (5.0, 15.0), (100.5, 301.5)],
)
def test_o9_b14_mutant_timeout_is_three_times_with_a_floor(
    covering: float, expected: float
) -> None:
    assert mutate_run.mutant_timeout(covering) == pytest.approx(expected)
    assert mutate_run.MIN_TIMEOUT_S == 10.0


def test_o9_b14_covering_tests_come_sorted_from_the_coverage_map(tmp_path: Path) -> None:
    ctx, sandbox, _ = _ctx(
        tmp_path, lambda _: "pass", covered={2: frozenset({"t.py::b", "t.py::a"}), 3: frozenset()}
    )
    assert mutate_run.covering_tests(ctx, MUTANT) == ["t.py::a", "t.py::b"]
    assert mutate_run.covering_tests(ctx, Mutant("calc.py", 3, 8, "ret:x\u2192None", "")) == []
    assert mutate_run.covering_tests(ctx, Mutant("calc.py", 8, 4, "ret:x\u2192None", "")) == []
    assert mutate_run.covering_tests(ctx, Mutant("other.py", 2, 9, LE, "")) == []
    ctx.shared.coverage = None
    assert mutate_run.covering_tests(ctx, MUTANT) == []
    assert sandbox.calls == []


def test_o9_b14_run_mutant_without_tests_survives_without_a_run(tmp_path: Path) -> None:
    ctx, sandbox, _ = _ctx(tmp_path, lambda _: "fail")
    before = (ctx.head_tree / "calc.py").stat().st_mtime_ns
    assert mutate_run.run_mutant(ctx, MUTANT, [], 30.0) == "survived"
    assert sandbox.calls == []
    assert (ctx.head_tree / "calc.py").read_text(encoding="utf-8") == HEAD_CALC
    assert (ctx.head_tree / "calc.py").stat().st_mtime_ns == before


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("fail", "killed"),
        ("error", "killed"),
        ("pass", "survived"),
        (RunResult(returncode=None, stdout="", stderr="", timed_out=True), "timeout"),
        (None, "killed"),
    ],
    ids=["fail", "error", "pass", "timeout", "no-result-file"],
)
def test_o9_b14_run_mutant_runs_the_covering_tests_on_the_mutated_file(
    tmp_path: Path, answer: Answer, expected: str
) -> None:
    ctx, sandbox, fake = _ctx(tmp_path, lambda _: answer)
    second = "tests/test_calc.py::test_again"
    assert mutate_run.run_mutant(ctx, MUTANT, {second, NODE}, 12.5) == expected
    # One run, in the head tree, of exactly the covering tests, while the file was the mutant.
    (call,) = sandbox.calls
    assert call["cwd"] == ctx.head_tree
    assert call["timeout"] == 12.5
    first = call["argv"].index(second)
    assert call["argv"][first : first + 2] == [second, NODE]  # sorted, side by side
    assert fake.sources == [MUTANT.source.encode("utf-8")]
    assert (ctx.head_tree / "calc.py").read_text(encoding="utf-8") == HEAD_CALC


def test_o9_b14_run_mutant_restores_the_exact_bytes_when_the_run_raises(tmp_path: Path) -> None:
    def explode(_: str) -> Answer:
        raise SandboxError("sandbox went away")

    ctx, sandbox, fake = _ctx(tmp_path, explode)
    original = HEAD_CALC.replace("\n", "\r\n").encode("utf-8") + b"# caf\xc3\xa9\r\n"
    (ctx.head_tree / "calc.py").write_bytes(original)
    mutant = Mutant("calc.py", 2, 9, LE, original.decode("utf-8").replace("a < b", "a <= b"))
    with pytest.raises(SandboxError, match="went away"):
        mutate_run.run_mutant(ctx, mutant, [NODE], 30.0)
    assert len(sandbox.calls) == 1
    assert fake.sources == [original.replace(b"a < b", b"a <= b")]
    assert (ctx.head_tree / "calc.py").read_bytes() == original


def _results(*results: str) -> list[tuple[Mutant, MutantResult]]:
    return [
        (Mutant("src/calc.py", 10 + n, n, LE, f"# mutant {n}\n"), cast("MutantResult", result))
        for n, result in enumerate(results)
    ]


def test_o9_b14_summarise_evidence() -> None:
    result = mutate_run.summarise(_results("killed", "survived", "timeout", "killed"), 9)
    assert result.id == "mutation.changed_lines"
    assert result.status == "warn"
    assert result.evidence == {
        "candidates": 9,
        "total": 4,
        "killed": 2,
        "survived": 1,
        "timeout": 1,
        "score": 66.7,
        "mutants": [
            {"file": "src/calc.py", "line": 10, "column": 0, "operator": LE, "result": "killed"},
            {"file": "src/calc.py", "line": 11, "column": 1, "operator": LE, "result": "survived"},
            {"file": "src/calc.py", "line": 12, "column": 2, "operator": LE, "result": "timeout"},
            {"file": "src/calc.py", "line": 13, "column": 3, "operator": LE, "result": "killed"},
        ],
        "survivors": [{"file": "src/calc.py", "line": 11, "operator": LE}],
    }
    json.dumps(result.evidence)


@pytest.mark.parametrize(
    ("results", "threshold", "status", "score"),
    [
        ((), None, "skipped", None),
        ((), 80.0, "skipped", None),
        (("killed", "killed"), None, "pass", 100.0),
        (("killed", "killed"), 100.0, "pass", 100.0),
        (("killed", "killed", "survived"), None, "warn", 66.7),
        (("killed", "killed", "survived"), 50.0, "warn", 66.7),
        (("killed", "killed", "survived"), 66.7, "warn", 66.7),
        (("killed", "killed", "survived"), 66.8, "fail", 66.7),
        (("survived",), 0.0, "warn", 0.0),
        (("survived",), 0.1, "fail", 0.0),
        (("timeout", "timeout"), 90.0, "pass", None),
        (("timeout", "killed"), None, "pass", 100.0),
    ],
)
def test_o9_b14_summarise_status(
    results: tuple[MutantResult, ...], threshold: float | None, status: str, score: float | None
) -> None:
    result = mutate_run.summarise(_results(*results), len(results), threshold)
    assert result.status == status
    assert result.evidence["score"] == score
    assert result.evidence["total"] == len(results)
    if status == "fail":
        assert result.evidence["fail_on"] == ["mutation_score_below"]
    else:
        assert "fail_on" not in result.evidence
    if status == "skipped":
        assert result.evidence["reason"] == "no mutants in changed lines"
        assert result.evidence["mutants"] == []
        assert result.evidence["survivors"] == []
    else:
        assert "reason" not in result.evidence


def test_o9_b14_summarise_caps_the_survivor_list_not_the_counts() -> None:
    results = _results(*(["survived"] * 60 + ["killed"] * 15))
    result = mutate_run.summarise(results, 500)
    survivors = result.evidence["survivors"]
    assert isinstance(survivors, list)
    assert len(survivors) == mutate_run.MAX_SURVIVORS == 50
    assert [entry["line"] for entry in survivors] == list(range(10, 60))
    assert result.evidence["truncated"] is True
    assert (result.evidence["survived"], result.evidence["killed"]) == (60, 15)
    assert (result.evidence["total"], result.evidence["candidates"]) == (75, 500)
    assert result.evidence["score"] == 20.0
    mutants = result.evidence["mutants"]
    assert isinstance(mutants, list)
    assert len(mutants) == 75
    assert "truncated" not in mutate_run.summarise(results[10:], 500).evidence


def test_o9_b14_stage_is_skipped_without_coverage_or_without_mutants(tmp_path: Path) -> None:
    ctx, sandbox, _ = _ctx(tmp_path / "a", lambda _: "fail")
    ctx.shared.coverage = None
    result = mutate_run.stage(ctx)
    assert (result.id, result.status) == ("mutation.changed_lines", "skipped")
    assert result.evidence["reason"] == "coverage stage did not run"
    # Only a test file changed: coverage is there, but no source line can be mutated.
    files = {"calc.py": HEAD_CALC, "tests/test_calc.py": TEST_CALC}
    base_tree, head_tree = make_trees(
        tmp_path / "b", files, {"tests/test_calc.py": TEST_CALC + "\n\nLIMIT = 1 + 1\n"}
    )
    other = make_ctx(base_tree, head_tree, sandbox=sandbox)
    other.shared.coverage = CoverageMap(executable={"calc.py": frozenset()}, covered={})
    result = mutate_run.stage(other)
    assert result.status == "skipped"
    assert result.evidence["reason"] == "no mutants in changed lines"
    assert (result.evidence["candidates"], result.evidence["total"]) == (0, 0)
    assert sandbox.calls == []


def test_o9_b14_stage_runs_each_mutant_of_the_changed_lines(tmp_path: Path) -> None:
    ctx, sandbox, fake = _ctx(tmp_path, _only_le_survives)
    result = mutate_run.stage(ctx)
    assert result.status == "warn"
    evidence = _evidence(result)
    assert _keys(evidence) == KEYS  # nothing from the unchanged `keep` on lines 7 and 8
    assert _outcomes(evidence) == ["survived", "killed", "killed"]
    assert {m["file"] for m in evidence["mutants"]} == {"calc.py"}
    counts = [evidence[key] for key in ("candidates", "total", "killed", "survived", "timeout")]
    assert counts == [3, 3, 2, 1, 0]
    assert evidence["score"] == 66.7
    assert evidence["survivors"] == [{"file": "calc.py", "line": 2, "operator": LE}]
    assert "truncated" not in evidence
    # One run per mutant, each with the covering test and 3 x the 7 s the head suite took.
    assert len(sandbox.calls) == 3
    assert all(NODE in call["argv"] and call["cwd"] == ctx.head_tree for call in sandbox.calls)
    assert [call["timeout"] for call in sandbox.calls] == [21.0, 21.0, 21.0]
    assert len(set(fake.sources)) == 3
    assert HEAD_CALC.encode("utf-8") not in fake.sources
    assert (ctx.head_tree / "calc.py").read_text(encoding="utf-8") == HEAD_CALC


def test_o9_b14_stage_uncovered_mutants_survive_unrun_and_the_rule_fails(tmp_path: Path) -> None:
    config = Config(fail_on=FailOn(mutation_score_below=50.0))
    ctx, sandbox, _ = _ctx(
        tmp_path, lambda _: "fail", covered={2: frozenset({NODE}), 3: frozenset()}, config=config
    )
    result = mutate_run.stage(ctx)
    assert result.status == "fail"
    assert result.evidence["fail_on"] == ["mutation_score_below"]
    assert _outcomes(_evidence(result)) == ["killed", "survived", "survived"]
    assert result.evidence["score"] == 33.3
    assert len(sandbox.calls) == 1


def test_o9_b14_stage_samples_with_the_run_seed(tmp_path: Path) -> None:
    config = Config(budget=Budget(max_mutants=2))
    picked: list[list[tuple[int, int, str]]] = []
    for turn, seed in enumerate((7, 7, 9, 10)):
        ctx, sandbox, _ = _ctx(
            tmp_path / str(turn), lambda _: "fail", covered={}, config=config, seed=seed
        )
        evidence = _evidence(mutate_run.stage(ctx))
        assert (evidence["candidates"], evidence["total"]) == (3, 2)
        assert _keys(evidence) == [KEYS[i] for i in sorted(random.Random(seed).sample(range(3), 2))]
        assert _outcomes(evidence) == ["survived", "survived"]
        assert sandbox.calls == []  # no line is covered here, so nothing needs a run
        picked.append(_keys(evidence))
    assert picked == [KEYS[:2], KEYS[:2], KEYS[1:], [KEYS[0], KEYS[2]]]


def test_o9_b14_stage_stops_when_the_budget_is_spent(tmp_path: Path) -> None:
    now = [0.0]

    def slow(source: str) -> Answer:
        now[0] += 60.0
        return _only_le_survives(source)

    ctx, sandbox, _ = _ctx(
        tmp_path / "a", slow, duration_s=30.0, deadline=100.0, clock=lambda: now[0]
    )
    result = mutate_run.stage(ctx)
    assert result.status == "warn"
    assert _keys(_evidence(result)) == KEYS[:2]
    assert _outcomes(_evidence(result)) == ["survived", "killed"]
    assert (result.evidence["candidates"], result.evidence["total"]) == (3, 2)
    assert (result.evidence["truncated"], result.evidence["reason"]) == (True, "budget")
    # Each run may take 3 x 30 s, but never longer than the time that is left.
    assert [call["timeout"] for call in sandbox.calls] == [90.0, 40.0]
    assert (ctx.head_tree / "calc.py").read_text(encoding="utf-8") == HEAD_CALC

    late, sandbox, _ = _ctx(tmp_path / "b", slow, deadline=100.0, clock=lambda: 100.0)
    result = mutate_run.stage(late)
    assert result.status == "skipped"
    assert (result.evidence["truncated"], result.evidence["reason"]) == (True, "budget")
    assert (result.evidence["candidates"], result.evidence["total"]) == (3, 0)
    assert sandbox.calls == []


def test_o9_b14_stage_with_real_test_runs(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BASE_CALC, "tests/test_calc.py": TEST_CALC}, {"calc.py": HEAD_CALC}
    )
    ctx = make_ctx(base_tree, head_tree, sandbox=LocalSandbox())
    ctx.shared.head_run = SuiteRun({JUNIT_ID: "pass"}, ran=True, duration_s=1.0)
    ctx.shared.coverage = CoverageMap(
        executable={"calc.py": frozenset({1, 2, 3, 4, 7, 8})},
        covered={"calc.py": {2: frozenset({NODE}), 3: frozenset({NODE})}},
    )
    result = mutate_run.stage(ctx)
    assert _keys(_evidence(result)) == KEYS
    # The test never calls is_below with equal arguments, so `<=` goes unnoticed.
    assert _outcomes(_evidence(result)) == ["survived", "killed", "killed"]
    assert result.status == "warn"
    assert result.evidence["survivors"] == [{"file": "calc.py", "line": 2, "operator": LE}]
    assert (head_tree / "calc.py").read_text(encoding="utf-8") == HEAD_CALC


def _run(repo: Path, out: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(
        ["run", "--path", str(repo), "--base", "main", "--head", "pr", "--out", str(out)]
        + ["--stages", "diff,tests,coverage,mutation", "--sandbox", "none", *extra]
    )
    return code, json.loads((out / "evidence.json").read_text(encoding="utf-8"))


def _mutation(report: dict[str, Any]) -> dict[str, Any]:
    (check,) = [c for c in report["checks"] if c["id"] == "mutation.changed_lines"]
    return check


def test_o9_ac07_a_weakly_tested_comparison_is_listed_as_a_surviving_mutant(
    tmp_path: Path,
) -> None:
    # Head changes line 2 only, to `if a < b:`. The one test never tries equal arguments.
    base = BASE_CALC.replace("return 1", "return True")
    repo = make_repo(
        tmp_path, {"calc.py": base, "tests/test_calc.py": TEST_CALC}, {"calc.py": HEAD_CALC}
    )
    code, report = _run(repo, tmp_path / "out", "--seed", "7")
    assert code == 0
    assert report["sandbox"] == "none"
    check = _mutation(report)
    assert check["status"] == "warn"
    evidence = check["evidence"]
    assert evidence["survivors"] == [{"file": "calc.py", "line": 2, "operator": LE}]
    assert evidence["mutants"] == [
        {"file": "calc.py", "line": 2, "column": 9, "operator": LE, "result": "survived"}
    ]
    # No mutant outside the changed hunk: `return x + 1` on line 8 offers three and gets none.
    assert {(m["file"], m["line"]) for m in evidence["mutants"]} <= {("calc.py", 2)}
    counts = [evidence[key] for key in ("candidates", "total", "killed", "survived", "timeout")]
    assert counts == [1, 1, 0, 1, 0]
    assert evidence["score"] == 0.0


def test_o9_ac08_five_of_thirteen_mutants_run_and_the_same_five_for_one_seed(
    tmp_path: Path,
) -> None:
    rules = "budget:\n  mutation:\n    max_mutants: 5\n"
    stub = "def area(w, h):\n    return 0\n\n\ndef blend(a, b, c):\n    return 0\n"
    full = (
        "def area(w, h):\n    return w * h\n\n\n"
        "def blend(a, b, c):\n    return a * 2 + b * 3 - c % 5 if a < b else 0\n"
    )
    test = "from calc import area\n\n\ndef test_area():\n    assert area(2, 3) == 6\n"
    repo = make_repo(
        tmp_path,
        {"calc.py": stub, "tests/test_calc.py": test, ".patch-evidence.yml": rules},
        {"calc.py": full},
    )
    runs = [_run(repo, tmp_path / f"out{n}", "--seed", "7") for n in (1, 2)]
    assert [code for code, _ in runs] == [0, 0]
    first, second = (_mutation(report) for _, report in runs)
    assert first["evidence"]["candidates"] == 13
    assert first["evidence"]["total"] == 5
    assert len(first["evidence"]["mutants"]) == 5
    assert first["evidence"] == second["evidence"]
    assert first["status"] == second["status"] == "warn"
    # The five are the seeded pick from the thirteen candidates of lines 2 and 6, in their order.
    candidates = mutate.generate(full, "calc.py", {2, 6})
    expected = [candidates[i] for i in sorted(random.Random(7).sample(range(13), 5))]
    assert _keys(first["evidence"]) == [(m.line, m.column, m.operator) for m in expected]
    # Line 2 is run by the test and both its mutants die; line 6 is never run, so its survive.
    for entry in first["evidence"]["mutants"]:
        assert entry["result"] == ("killed" if entry["line"] == 2 else "survived")
