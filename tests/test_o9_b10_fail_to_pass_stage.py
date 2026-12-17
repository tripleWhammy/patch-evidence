"""Bead B10, `tests.fail_to_pass` as a stage."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

import pytest

from patch_evidence.adapters.base import SuiteRun
from patch_evidence.adapters.python.fail_to_pass import MAX_TESTS_LISTED, judge, stage
from patch_evidence.config import Config, FailOn
from patch_evidence.sandbox import RunResult
from tests.o9_support import FakeSandbox, make_ctx, make_trees

BUGGY = "def add(a, b):\n    return a - b\n\n\ndef twice(a):\n    return a * 2\n"
FIXED = BUGGY.replace("a - b", "a + b")
TEST_ADD = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
TEST_BOTH = (
    "from calc import add, twice\n\n\ndef test_add():\n    assert add(2, 3) == 5\n\n\n"
    "def test_twice():\n    assert twice(2) == 4\n"
)
TEST_FILE = "tests/test_calc.py"
ADD = "tests.test_calc::test_add"
TWICE = "tests.test_calc::test_twice"
JUNIT_FLAG = "--junitxml="
HEAD_RAN = SuiteRun(outcomes={}, ran=True)
Suite = Mapping[str, str] | RunResult | None


def junit(outcomes: Mapping[str, str]) -> str:
    cases: list[str] = []
    for test_id, outcome in outcomes.items():
        classname, _, name = test_id.rpartition("::")
        inner = {"pass": "", "fail": "<failure/>", "error": "<error/>", "skip": "<skipped/>"}
        cases.append(
            f"<testcase classname={quoteattr(classname)} name={quoteattr(name)}>"
            f"{inner[outcome]}</testcase>"
        )
    return f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>"


class SuiteSandbox(FakeSandbox):
    """The n-th command writes ``suites[n]`` as its JUnit file (``None``: nothing; a `RunResult`
    is handed back as it is). It also notes what the test file contained when the command started."""

    def __init__(self, *suites: Suite, clock: Clock | None = None) -> None:
        super().__init__(self._result)
        self._pending = list(suites)
        self._clock = clock
        self.seen: list[str | None] = []

    def _result(self, argv: Sequence[str]) -> RunResult:
        cwd: Path = self.calls[-1]["cwd"]
        test_file = cwd / TEST_FILE
        self.seen.append(test_file.read_text(encoding="utf-8") if test_file.is_file() else None)
        if self._clock is not None:
            self._clock.now += 40.0
        plan: Suite = self._pending.pop(0) if self._pending else {}
        if isinstance(plan, RunResult):
            return plan
        if plan is not None:
            (target,) = [Path(a[len(JUNIT_FLAG) :]) for a in argv if a.startswith(JUNIT_FLAG)]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(junit(plan), encoding="utf-8")
        return RunResult(returncode=0, stdout="", stderr="")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("base", "head", "verdict"),
    [
        ("fail", "pass", "valid"),
        ("pass", "pass", "pre_pass"),
        ("fail", "fail", "broken"),
        ("pass", "fail", "broken"),
        ("fail", "error", "broken"),
        ("error", "pass", "error"),
        ("error", "fail", "error"),
        ("skip", "pass", "error"),
        (None, "pass", "error"),
        (None, "fail", "error"),
    ],
)
def test_o9_b10_judge_verdict_table(base: Any, head: Any, verdict: str) -> None:
    on_base: dict[str, Any] = {} if base is None else {"t::a": base}
    result = judge(on_base, {"t::a": head})
    counts = {name: int(name == verdict) for name in ("valid", "pre_pass", "broken", "error")}
    assert result.evidence == {
        "tests": [{"id": "t::a", "verdict": verdict}],
        **counts,
        "unchanged": 0,
        **({"reason": result.evidence["reason"]} if verdict == "error" else {}),
    }
    assert result.status == ("pass" if verdict == "valid" else "warn")
    if verdict == "error":
        assert "could not run on base" in str(result.evidence["reason"])


@pytest.mark.parametrize(
    ("head", "rule", "status", "fail_on"),
    [
        ({"t::a": "pass", "t::b": "pass"}, False, "warn", None),
        ({"t::a": "pass", "t::b": "pass"}, True, "fail", ["pre_pass_tests"]),
        ({"t::a": "pass"}, True, "pass", None),
        ({"t::a": "pass", "t::c": "fail"}, True, "warn", None),
        ({"t::a": "pass", "t::new": "pass"}, True, "warn", None),
        ({"t::b": "pass", "t::new": "pass"}, True, "fail", ["pre_pass_tests"]),
    ],
)
def test_o9_b10_judge_status_follows_the_rule(
    head: dict[str, Any], rule: bool, status: str, fail_on: list[str] | None
) -> None:
    base: dict[str, Any] = {"t::a": "fail", "t::b": "pass", "t::c": "fail"}
    result = judge(base, head, fail_on_pre_pass=rule)
    assert result.status == status
    assert result.evidence.get("fail_on") == fail_on
    assert ("reason" in result.evidence) == ("t::new" in head)


def test_o9_b10_judge_without_a_base_result_marks_every_test_error() -> None:
    result = judge(None, {"t::a": "pass", "t::b": "fail"}, fail_on_pre_pass=True)
    assert result.status == "warn"
    assert result.evidence["tests"] == [
        {"id": "t::a", "verdict": "error"},
        {"id": "t::b", "verdict": "error"},
    ]
    assert (result.evidence["error"], result.evidence["valid"]) == (2, 0)
    assert "could not run on base" in str(result.evidence["reason"])


def test_o9_b10_judge_leaves_out_skipped_and_untouched_tests() -> None:
    head: dict[str, Any] = {
        "t::new": "pass",
        "t::kept[1]": "pass",
        "t::kept[2]": "fail",
        "t::later": "skip",
    }
    base: dict[str, Any] = {"t::new": "fail", "t::kept[1]": "pass", "t::kept[2]": "pass"}
    result = judge(base, head, untouched={"t::kept[1]", "t::kept[2]", "t::gone"})
    assert result.status == "pass"
    assert result.evidence == {
        "tests": [{"id": "t::new", "verdict": "valid"}],
        "valid": 1,
        "pre_pass": 0,
        "broken": 0,
        "error": 0,
        "unchanged": 2,
    }


@pytest.mark.parametrize(
    ("head", "untouched", "reason"),
    [
        ({"t::a": "pass"}, ["t::a"], "the changed test files hold no added or changed test"),
        ({}, [], "no test in the changed files ran"),
        ({"t::a": "skip"}, [], "no test in the changed files ran"),
    ],
)
def test_o9_b10_judge_with_nothing_to_judge_warns_with_the_reason(
    head: dict[str, Any], untouched: list[str], reason: str
) -> None:
    result = judge({"t::a": "pass"}, head, untouched, fail_on_pre_pass=True)
    assert result.status == "warn"
    assert result.evidence["tests"] == []
    assert result.evidence["reason"] == reason
    assert "fail_on" not in result.evidence


def test_o9_b10_judge_caps_the_list_and_keeps_the_counts_exact() -> None:
    ids = [f"t::case[{n:03d}]" for n in range(MAX_TESTS_LISTED + 50)]
    head: dict[str, Any] = dict.fromkeys(reversed(ids), "pass")
    base: dict[str, Any] = dict.fromkeys(ids, "fail")
    base[ids[-1]] = "pass"
    cut = judge(base, head, fail_on_pre_pass=True)
    assert cut.evidence["tests"] == [{"id": i, "verdict": "valid"} for i in ids[:MAX_TESTS_LISTED]]
    assert cut.evidence["truncated"] is True
    assert (cut.evidence["valid"], cut.evidence["pre_pass"]) == (MAX_TESTS_LISTED + 49, 1)
    assert cut.status == "fail"  # decided on the counts, not on the list that was cut

    whole = judge(base, {i: "pass" for i in ids[:MAX_TESTS_LISTED]})
    assert "truncated" not in whole.evidence
    assert whole.status == "pass"


@pytest.mark.parametrize(
    ("changes", "status", "reason"),
    [
        ([("M", "calc.py")], "warn", "no added or changed tests"),
        ([("M", "README.md")], "skipped", "no changed test files"),
        ([("D", TEST_FILE)], "skipped", "no changed test files"),
        ([], "skipped", "no changed test files"),
    ],
)
def test_o9_b10_stage_without_changed_test_files(
    tmp_path: Path, changes: list[tuple[str, str]], status: str, reason: str
) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    sandbox = FakeSandbox()
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox, changes=changes)
    result = stage(ctx)
    assert (result.id, result.status) == ("tests.fail_to_pass", status)
    assert result.evidence == {"reason": reason}
    assert sandbox.calls == []


def test_o9_b10_stage_needs_the_tests_stage(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, TEST_FILE: TEST_ADD}
    )
    sandbox = FakeSandbox()
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    result = stage(ctx)
    assert (result.id, result.status) == ("tests.fail_to_pass", "skipped")
    assert result.evidence == {"reason": "tests stage did not run"}
    assert sandbox.calls == []


def test_o9_b10_stage_runs_head_then_base_through_the_sandbox(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, TEST_FILE: TEST_ADD}
    )
    sandbox = SuiteSandbox({ADD: "pass"}, {ADD: "fail"})
    ctx = make_ctx(base_tree, head_tree, config=Config(test_timeout_s=33.0), sandbox=sandbox)
    ctx.shared.head_run = HEAD_RAN
    result = stage(ctx)
    assert (result.id, result.status) == ("tests.fail_to_pass", "pass")
    assert result.evidence == {
        "tests": [{"id": ADD, "verdict": "valid"}],
        "valid": 1,
        "pre_pass": 0,
        "broken": 0,
        "error": 0,
        "unchanged": 0,
        "files": [TEST_FILE],
    }
    assert [call["cwd"] for call in sandbox.calls] == [head_tree, base_tree]
    assert sandbox.seen == [TEST_ADD, TEST_ADD]  # head's test file was copied onto base first
    for call in sandbox.calls:
        assert TEST_FILE in call["argv"]
        assert any(arg.startswith(JUNIT_FLAG) for arg in call["argv"])
        assert call["timeout"] == 33.0
    assert (base_tree / "calc.py").read_text(encoding="utf-8") == BUGGY
    assert ctx.shared.head_run is HEAD_RAN


@pytest.mark.parametrize(("rule", "status"), [(False, "warn"), (True, "fail")])
def test_o9_b10_stage_pre_pass_warns_or_fails_under_the_rule(
    tmp_path: Path, rule: bool, status: str
) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, TEST_FILE: TEST_BOTH}
    )
    sandbox = SuiteSandbox({ADD: "pass", TWICE: "pass"}, {ADD: "fail", TWICE: "pass"})
    config = Config(fail_on=FailOn(pre_pass_tests=rule))
    ctx = make_ctx(base_tree, head_tree, config=config, sandbox=sandbox)
    ctx.shared.head_run = HEAD_RAN
    result = stage(ctx)
    assert result.status == status
    assert result.evidence["tests"] == [
        {"id": ADD, "verdict": "valid"},
        {"id": TWICE, "verdict": "pre_pass"},
    ]
    assert result.evidence.get("fail_on") == (["pre_pass_tests"] if rule else None)
    assert result.evidence["files"] == [TEST_FILE]


def test_o9_b10_stage_counts_tests_the_pull_request_left_alone_as_unchanged(
    tmp_path: Path,
) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY, TEST_FILE: TEST_BOTH.replace("== 4", "== 4  # old")}, {}
    )
    (head_tree / TEST_FILE).write_text(
        TEST_BOTH.replace("(2, 3) == 5", "(1, 1) == 2"), encoding="utf-8"
    )
    head = {ADD: "pass", TWICE: "pass", f"{TWICE}[x]": "pass"}
    sandbox = SuiteSandbox(head, {ADD: "fail", TWICE: "pass", f"{TWICE}[x]": "pass"})
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox, changes=[("M", TEST_FILE)])
    ctx.shared.head_run = HEAD_RAN
    result = stage(ctx)
    assert result.status == "pass"
    assert result.evidence["tests"] == [{"id": ADD, "verdict": "valid"}]
    assert (result.evidence["valid"], result.evidence["unchanged"]) == (1, 2)


def test_o9_b10_stage_head_without_a_result_is_an_error_and_base_is_not_run(
    tmp_path: Path,
) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, TEST_FILE: TEST_ADD}
    )
    sandbox = SuiteSandbox(None)
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    ctx.shared.head_run = HEAD_RAN
    result = stage(ctx)
    assert (result.id, result.status) == ("tests.fail_to_pass", "error")
    assert result.evidence["reason"] == "the test command gave no result on head"
    assert [call["cwd"] for call in sandbox.calls] == [head_tree]


def test_o9_b10_stage_base_without_a_result_marks_the_tests_error(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, TEST_FILE: TEST_ADD}
    )
    timed_out = RunResult(None, "", "", timed_out=True)
    sandbox = SuiteSandbox({ADD: "pass"}, timed_out)
    config = Config(fail_on=FailOn(pre_pass_tests=True))
    ctx = make_ctx(base_tree, head_tree, config=config, sandbox=sandbox)
    ctx.shared.head_run = HEAD_RAN
    result = stage(ctx)
    assert result.status == "warn"
    assert result.evidence["tests"] == [{"id": ADD, "verdict": "error"}]
    assert "could not run on base" in str(result.evidence["reason"])


def test_o9_b10_stage_gives_each_run_the_time_left_and_skips_when_it_is_spent(
    tmp_path: Path,
) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, TEST_FILE: TEST_ADD}
    )
    clock = Clock()
    sandbox = SuiteSandbox({ADD: "pass"}, {ADD: "fail"}, clock=clock)  # 40 s for each run
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox, deadline=100.0, clock=clock)
    ctx.shared.head_run = HEAD_RAN
    assert stage(ctx).status == "pass"
    assert [call["timeout"] for call in sandbox.calls] == [100.0, 60.0]

    late = SuiteSandbox(RunResult(None, "", "", timed_out=True), clock=clock)
    spent = make_ctx(
        base_tree,
        head_tree,
        sandbox=late,
        changes=ctx.changes,  # as before the first run copied the test file onto base
        deadline=clock.now + 30.0,
        clock=clock,
    )
    spent.shared.head_run = HEAD_RAN
    result = stage(spent)
    assert (result.status, result.evidence) == ("skipped", {"reason": "budget"})
    assert [call["timeout"] for call in late.calls] == [30.0]


def test_o9_b10_stage_real_run_judges_a_valid_and_a_pre_pass_test(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, TEST_FILE: TEST_BOTH}
    )
    ctx = make_ctx(base_tree, head_tree, config=Config(fail_on=FailOn(pre_pass_tests=True)))
    ctx.shared.head_run = HEAD_RAN
    result = stage(ctx)
    assert result.id == "tests.fail_to_pass"
    assert result.evidence == {
        "tests": [{"id": ADD, "verdict": "valid"}, {"id": TWICE, "verdict": "pre_pass"}],
        "valid": 1,
        "pre_pass": 1,
        "broken": 0,
        "error": 0,
        "unchanged": 0,
        "files": [TEST_FILE],
        "fail_on": ["pre_pass_tests"],
    }
    assert result.status == "fail"
    assert (base_tree / TEST_FILE).read_text(encoding="utf-8") == TEST_BOTH
