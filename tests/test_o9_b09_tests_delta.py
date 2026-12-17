"""Bead B09, `tests.delta`."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from xml.sax.saxutils import quoteattr

import pytest

from patch_evidence.adapters.base import SuiteRun
from patch_evidence.adapters.python.tests import (
    MAX_LISTED,
    VENV_DIR,
    command_argv,
    delta,
    install,
    run_suite,
    stage,
)
from patch_evidence.config import Config, FailOn
from patch_evidence.report.model import MAX_TEXT
from patch_evidence.sandbox import RunResult
from tests.o9_support import FakeSandbox, make_ctx, make_trees

CALC = "def add(a, b):\n    return a + b\n"
BROKEN = "def add(a, b):\n    return a - b\n"
TEST_ADD = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
ADD = "tests.test_calc::test_add"
TWICE = "tests.test_calc::test_twice"
JUNIT_FLAG = "--junitxml="
OK = RunResult(returncode=0, stdout="", stderr="")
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


def junit_path(argv: Sequence[str]) -> Path | None:
    for arg in argv:
        if arg.startswith(JUNIT_FLAG):
            return Path(arg[len(JUNIT_FLAG) :])
    return None


def suite_sandbox(
    *suites: Suite, other: Callable[[Sequence[str]], RunResult] | None = None
) -> FakeSandbox:
    """A sandbox whose n-th test-suite command writes ``suites[n]`` as its JUnit file.

    ``None`` writes nothing, a `RunResult` is handed back as it is (and writes nothing). Commands
    without a JUnit flag (installs) succeed, or go to ``other``.
    """
    pending = list(suites)

    def result(argv: Sequence[str]) -> RunResult:
        target = junit_path(argv)
        if target is None:
            return other(argv) if other is not None else OK
        plan: Suite = pending.pop(0) if pending else {}
        if isinstance(plan, RunResult):
            return plan
        if plan is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(junit(plan), encoding="utf-8")
        return RunResult(returncode=0, stdout="", stderr="", duration_s=1.5)

    return FakeSandbox(result)


def suite_calls(sandbox: FakeSandbox) -> list[dict[str, Any]]:
    return [call for call in sandbox.calls if junit_path(call["argv"]) is not None]


def ran(outcomes: Mapping[str, Any]) -> SuiteRun:
    return SuiteRun(outcomes=outcomes, ran=True)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("base", "head", "flaky", "expected"),
    [
        ({"t::a": "pass"}, {"t::a": "fail"}, (), {"new_failures": ["t::a"]}),
        ({"t::a": "pass"}, {"t::a": "error"}, (), {"new_failures": ["t::a"]}),
        ({"t::a": "fail"}, {"t::a": "pass"}, (), {"fixed": ["t::a"]}),
        ({"t::a": "error"}, {"t::a": "pass"}, (), {"fixed": ["t::a"]}),
        ({"t::a": "fail"}, {"t::a": "fail"}, (), {}),
        ({"t::a": "pass"}, {"t::a": "pass"}, (), {}),
        ({"t::a": "pass"}, {"t::a": "skip"}, (), {}),
        ({"t::a": "skip"}, {"t::a": "fail"}, (), {}),
        ({}, {"t::a": "fail", "t::b": "pass"}, (), {"added": 2}),
        ({"t::a": "pass", "t::b": "fail"}, {}, (), {"removed": 2}),
        ({"t::a": "pass"}, {"t::a": "fail"}, ("t::a",), {"flaky": ["t::a"]}),
        (
            {"t::a": "pass", "t::b": "pass", "t::old": "pass", "t::c": "fail"},
            {"t::b": "fail", "t::a": "error", "t::new": "pass", "t::c": "pass", "t::z": "fail"},
            ("t::z", "t::b", "t::z"),
            {
                "new_failures": ["t::a"],
                "fixed": ["t::c"],
                "flaky": ["t::b", "t::z"],
                "added": 2,
                "removed": 1,
            },
        ),
    ],
)
def test_o9_b09_delta_table(
    base: dict[str, Any], head: dict[str, Any], flaky: tuple[str, ...], expected: dict[str, object]
) -> None:
    empty: dict[str, object] = {
        "new_failures": [],
        "fixed": [],
        "flaky": [],
        "added": 0,
        "removed": 0,
    }
    assert delta(ran(base), ran(head), flaky) == {**empty, **expected}


def test_o9_b09_delta_with_no_base_result_counts_every_head_test_as_added() -> None:
    base = SuiteRun(outcomes={}, ran=False, reason="timeout")
    evidence = delta(base, ran({"t::a": "fail", "t::b": "pass"}))
    assert evidence == {"new_failures": [], "fixed": [], "flaky": [], "added": 2, "removed": 0}


def test_o9_b09_delta_sorts_caps_and_clips_its_lists() -> None:
    ids = [f"t::case_{n:03d}" for n in range(MAX_LISTED + 10)]
    long_id = "t::" + "x" * (MAX_TEXT + 100)
    base = ran(dict.fromkeys([*reversed(ids), long_id], "pass"))
    head = ran(dict.fromkeys([*ids, long_id], "fail"))
    cut = delta(base, head)
    assert cut["new_failures"] == ids[:MAX_LISTED]
    assert cut["truncated"] is True
    assert (cut["added"], cut["removed"]) == (0, 0)

    kept = delta(ran({long_id: "fail"}), ran({long_id: "pass"}))
    assert "truncated" not in kept
    (fixed,) = cast(list[str], kept["fixed"])
    assert len(fixed) == MAX_TEXT and fixed.startswith("t::xxx")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("python -m pytest", [sys.executable, "-m", "pytest"]),
        ("python3 -m pytest -x", [sys.executable, "-m", "pytest", "-x"]),
        ("pytest -k 'add or twice'", ["pytest", "-k", "add or twice"]),
        ("tox -e python", ["tox", "-e", "python"]),
    ],
)
def test_o9_b09_command_argv_splits_and_resolves_python(
    tmp_path: Path, command: str, expected: list[str]
) -> None:
    assert command_argv(command, tmp_path) == expected


def test_o9_b09_command_argv_prefers_the_venv_of_the_tree(tmp_path: Path) -> None:
    python = tmp_path / VENV_DIR / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    assert command_argv("python -m pytest", tmp_path) == [str(python), "-m", "pytest"]
    assert command_argv("pytest", tmp_path) == ["pytest"]


@pytest.mark.parametrize("command", ["", "   ", "pytest 'unclosed"])
def test_o9_b09_command_argv_rejects_what_it_cannot_split(tmp_path: Path, command: str) -> None:
    with pytest.raises(ValueError):
        command_argv(command, tmp_path)


def test_o9_b09_install_without_a_command_calls_nothing(tmp_path: Path) -> None:
    sandbox = FakeSandbox()
    assert install(tmp_path, Config(), sandbox, timeout=30.0) is None
    assert sandbox.calls == []


def test_o9_b09_install_makes_a_venv_then_runs_the_command_inside_it(tmp_path: Path) -> None:
    venv = tmp_path / VENV_DIR

    def result(argv: Sequence[str]) -> RunResult:
        if "venv" in argv:  # what `python -m venv` would leave behind
            (venv / "bin").mkdir(parents=True)
            (venv / "bin" / "python").write_text("", encoding="utf-8")
        return OK

    sandbox = FakeSandbox(result)
    config = Config(install_command="python -m pip install -e .")
    assert install(tmp_path, config, sandbox, timeout=30.0) is None
    first, second = sandbox.calls
    assert first["argv"] == [sys.executable, "-m", "venv", "--system-site-packages", VENV_DIR]
    assert second["argv"] == [str(venv / "bin" / "python"), "-m", "pip", "install", "-e", "."]
    assert (first["cwd"], second["cwd"]) == (tmp_path, tmp_path)
    assert (first["timeout"], second["timeout"]) == (30.0, 30.0)
    assert second["env"]["VIRTUAL_ENV"] == str(venv)
    assert second["env"]["PATH"].startswith(str(venv / "bin") + os.pathsep)


@pytest.mark.parametrize(
    ("results", "reason", "calls"),
    [
        ([RunResult(1, "", "LEAK")], "install failed", 1),
        ([RunResult(None, "", "LEAK", timed_out=True)], "install timed out", 1),
        ([OK, RunResult(2, "LEAK", "LEAK")], "install failed", 2),
        ([OK, RunResult(None, "", "", timed_out=True)], "install timed out", 2),
        ([OK, RunResult(None, "", "LEAK: no such file")], "install failed", 2),
    ],
)
def test_o9_b09_install_reports_failure_without_command_output(
    tmp_path: Path, results: list[RunResult], reason: str, calls: int
) -> None:
    sandbox = FakeSandbox(results)
    config = Config(install_command="pip install .")
    assert install(tmp_path, config, sandbox, timeout=5.0) == reason
    assert len(sandbox.calls) == calls


def test_o9_b09_run_suite_builds_the_command_and_reads_the_result(tmp_path: Path) -> None:
    sandbox = suite_sandbox({ADD: "pass", TWICE: "fail"})
    run = run_suite(
        tmp_path,
        Config(),
        sandbox,
        timeout=42.0,
        select=["tests/test_calc.py"],
        extra_args=["-p", "some.plugin"],
        extra_env={"SOME_FLAG": "1"},
    )
    assert run == SuiteRun(outcomes={ADD: "pass", TWICE: "fail"}, ran=True, duration_s=1.5)
    (call,) = sandbox.calls
    argv = call["argv"]
    result_file = junit_path(argv)
    assert result_file is not None
    assert argv == [
        sys.executable,
        "-m",
        "pytest",
        "tests/test_calc.py",
        f"{JUNIT_FLAG}{result_file}",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "some.plugin",
    ]
    assert result_file.is_absolute() and result_file.is_relative_to(tmp_path)
    assert not result_file.exists()
    assert (call["cwd"], call["timeout"]) == (tmp_path, 42.0)
    assert call["env"]["SOME_FLAG"] == "1"
    assert "VIRTUAL_ENV" not in call["env"]


def test_o9_b09_run_suite_uses_the_venv_when_the_tree_has_one(tmp_path: Path) -> None:
    venv = tmp_path / VENV_DIR
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("", encoding="utf-8")
    sandbox = suite_sandbox({ADD: "pass"})
    assert run_suite(tmp_path, Config(), sandbox, timeout=5.0).ran is True
    (call,) = sandbox.calls
    assert call["argv"][0] == str(venv / "bin" / "python")
    assert call["env"]["VIRTUAL_ENV"] == str(venv)
    assert call["env"]["PATH"].startswith(str(venv / "bin") + os.pathsep)


def test_o9_b09_run_suite_without_a_result_says_why(tmp_path: Path) -> None:
    timed_out = RunResult(None, "", "", timed_out=True, duration_s=9.0)
    slow = run_suite(tmp_path, Config(), suite_sandbox(timed_out), timeout=9.0)
    assert slow == SuiteRun(outcomes={}, ran=False, duration_s=9.0, reason="timeout")

    silent = run_suite(tmp_path, Config(), suite_sandbox(None), timeout=9.0)
    assert (silent.ran, silent.reason, dict(silent.outcomes)) == (False, "no result file", {})

    def garbled(argv: Sequence[str]) -> RunResult:
        target = junit_path(argv)
        assert target is not None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("<testsuites><testsuite>", encoding="utf-8")
        return RunResult(1, "", "")

    broken = run_suite(tmp_path, Config(), FakeSandbox(garbled), timeout=9.0)
    assert (broken.ran, broken.reason) == (False, "no result file")

    unused = FakeSandbox()
    bad = run_suite(tmp_path, Config(test_command="pytest 'unclosed"), unused, timeout=9.0)
    assert (bad.ran, bad.reason) == (False, "bad test command")
    assert unused.calls == []


def test_o9_b09_run_suite_never_reads_a_result_left_by_an_earlier_run(tmp_path: Path) -> None:
    first = suite_sandbox({ADD: "pass"})
    run_suite(tmp_path, Config(), first, timeout=5.0)
    stale = junit_path(first.calls[0]["argv"])
    assert stale is not None
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text(junit({ADD: "pass"}), encoding="utf-8")
    again = run_suite(tmp_path, Config(), suite_sandbox(None), timeout=5.0)
    assert (again.ran, again.reason) == (False, "no result file")


def test_o9_b09_stage_installs_cuts_the_network_then_runs_both_suites(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {"calc.py": CALC + "\n"})
    sandbox = suite_sandbox({ADD: "fail", TWICE: "pass"}, {ADD: "pass", "t::new": "pass"})
    config = Config(install_command="pip install .", test_timeout_s=77.0)
    ctx = make_ctx(base_tree, head_tree, config=config, sandbox=sandbox)
    result = stage(ctx)
    assert (result.id, result.status) == ("tests.delta", "pass")
    assert result.evidence == {
        "new_failures": [],
        "fixed": [ADD],
        "flaky": [],
        "added": 1,
        "removed": 1,
    }
    assert sandbox.events == ["run"] * 4 + ["network_off"] + ["run"] * 2
    assert [call["cwd"] for call in sandbox.calls] == [base_tree] * 2 + [head_tree] * 2 + [
        base_tree,
        head_tree,
    ]
    assert [call["argv"][:2] for call in sandbox.calls[:4:2]] == [[sys.executable, "-m"]] * 2
    assert [call["argv"] for call in sandbox.calls[1:4:2]] == [["pip", "install", "."]] * 2
    assert {call["timeout"] for call in sandbox.calls} == {77.0}
    assert ctx.shared.installed is True
    assert ctx.shared.base_run is not None and ctx.shared.base_run.outcomes[ADD] == "fail"
    assert ctx.shared.head_run is not None and ctx.shared.head_run.outcomes[ADD] == "pass"


def test_o9_b09_stage_without_install_command_still_cuts_the_network_first(
    tmp_path: Path,
) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {})
    sandbox = suite_sandbox({}, {})
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    assert stage(ctx).status == "pass"
    assert sandbox.events == ["network_off", "run", "run"]
    assert ctx.shared.installed is True

    again = suite_sandbox({}, {})
    later = replace(ctx, sandbox=again)  # the same shared state: already installed
    assert stage(later).status == "pass"
    assert again.events == ["run", "run"]


def test_o9_b09_stage_install_failure_is_an_error_with_the_network_off(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {})
    sandbox = suite_sandbox(other=lambda argv: OK if "venv" in argv else RunResult(1, "", "no"))
    ctx = make_ctx(
        base_tree, head_tree, config=Config(install_command="pip install ."), sandbox=sandbox
    )
    result = stage(ctx)
    assert (result.id, result.status) == ("tests.delta", "error")
    assert result.evidence == {"reason": "install failed"}
    assert sandbox.events == ["run", "run", "network_off"]
    assert suite_calls(sandbox) == []
    assert (ctx.shared.installed, ctx.shared.base_run, ctx.shared.head_run) == (False, None, None)


@pytest.mark.parametrize(("rule", "status"), [(False, "warn"), (True, "fail")])
def test_o9_b09_stage_new_failure_warns_or_fails_under_the_rule(
    tmp_path: Path, rule: bool, status: str
) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {"calc.py": BROKEN})
    sandbox = suite_sandbox({ADD: "pass"}, {ADD: "fail"}, {ADD: "fail"})
    config = Config(fail_on=FailOn(new_test_failures=rule))
    ctx = make_ctx(base_tree, head_tree, config=config, sandbox=sandbox)
    result = stage(ctx)
    assert result.status == status
    assert result.evidence["new_failures"] == [ADD]
    assert result.evidence["flaky"] == []
    assert result.evidence.get("fail_on") == (["new_test_failures"] if rule else None)
    assert [call["cwd"] for call in suite_calls(sandbox)] == [base_tree, head_tree, head_tree]


def test_o9_b09_stage_a_test_that_passes_on_the_retry_is_flaky_never_fail(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {"calc.py": BROKEN})
    first = {ADD: "fail", TWICE: "error", "t::new": "fail"}
    retry = {ADD: "pass", TWICE: "pass", "t::new": "fail"}
    sandbox = suite_sandbox({ADD: "pass", TWICE: "pass"}, first, retry)
    config = Config(fail_on=FailOn(new_test_failures=True))
    ctx = make_ctx(base_tree, head_tree, config=config, sandbox=sandbox)
    result = stage(ctx)
    assert result.status == "warn"
    assert result.evidence == {
        "new_failures": [],
        "fixed": [],
        "flaky": [ADD, TWICE],
        "added": 1,
        "removed": 0,
    }
    assert ctx.shared.head_run is not None and ctx.shared.head_run.outcomes == first


@pytest.mark.parametrize(
    ("head", "reason"),
    [(None, "no result file"), (RunResult(None, "", "", timed_out=True), "timeout")],
)
def test_o9_b09_stage_head_without_a_result_is_an_error(
    tmp_path: Path, head: Suite, reason: str
) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {"calc.py": BROKEN})
    sandbox = suite_sandbox({ADD: "pass"}, head)
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    result = stage(ctx)
    assert (result.status, result.evidence) == ("error", {"reason": reason})
    assert ctx.shared.head_run is None
    assert ctx.shared.base_run is not None and ctx.shared.base_run.ran is True
    assert len(suite_calls(sandbox)) == 2


def test_o9_b09_stage_base_without_a_result_warns_and_counts_head_as_added(
    tmp_path: Path,
) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {"calc.py": BROKEN})
    sandbox = suite_sandbox(None, {ADD: "pass", TWICE: "pass"})
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    result = stage(ctx)
    assert result.status == "warn"
    assert result.evidence["added"] == 2
    assert result.evidence["reason"] == "no base result: no result file"
    assert ctx.shared.base_run is not None and ctx.shared.base_run.ran is False
    assert ctx.shared.head_run is not None


def test_o9_b09_stage_gives_each_command_the_time_left_and_skips_when_it_is_spent(
    tmp_path: Path,
) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": CALC}, {"calc.py": BROKEN})
    clock = Clock()
    plans: list[Mapping[str, str] | RunResult] = [
        {ADD: "pass"},
        RunResult(None, "", "", timed_out=True),
    ]

    def result(argv: Sequence[str]) -> RunResult:
        clock.now += 40.0  # each suite run takes 40 s of a 60 s budget
        plan = plans.pop(0)
        if isinstance(plan, RunResult):
            return plan
        target = junit_path(argv)
        assert target is not None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(junit(plan), encoding="utf-8")
        return OK

    sandbox = FakeSandbox(result)
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox, deadline=60.0, clock=clock)
    outcome = stage(ctx)
    assert (outcome.status, outcome.evidence) == ("skipped", {"reason": "budget"})
    assert [call["timeout"] for call in sandbox.calls] == [60.0, 20.0]
    assert ctx.shared.head_run is None


def test_o9_b09_stage_real_run_finds_a_new_failure_and_a_flaky_test(tmp_path: Path) -> None:
    marker = tmp_path / "ran-once"
    steady = "def test_sometimes():\n    assert True\n"
    flaky = (
        "from pathlib import Path\n\n"
        f"MARKER = Path({str(marker)!r})\n\n\n"
        "def test_sometimes():\n"
        "    if not MARKER.exists():\n"
        '        MARKER.write_text("x")\n'
        '        raise AssertionError("fails the first time it runs")\n'
    )
    base_tree, head_tree = make_trees(
        tmp_path,
        {"calc.py": CALC, "tests/test_calc.py": TEST_ADD, "tests/test_flaky.py": steady},
        {"calc.py": BROKEN, "tests/test_flaky.py": flaky},
    )
    ctx = make_ctx(base_tree, head_tree, config=Config(fail_on=FailOn(new_test_failures=True)))
    result = stage(ctx)
    assert result.id == "tests.delta"
    assert result.evidence == {
        "new_failures": [ADD],
        "fixed": [],
        "flaky": ["tests.test_flaky::test_sometimes"],
        "added": 0,
        "removed": 0,
        "fail_on": ["new_test_failures"],
    }
    assert result.status == "fail"
    assert ctx.shared.installed is True
    assert ctx.shared.head_run is not None and ctx.shared.head_run.duration_s > 0
    assert ctx.shared.head_run.outcomes == {
        ADD: "fail",
        "tests.test_flaky::test_sometimes": "fail",
    }
