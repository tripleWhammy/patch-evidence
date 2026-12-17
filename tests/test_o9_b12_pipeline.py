"""Bead B12, the pipeline."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from patch_evidence import pipeline
from patch_evidence.adapters.base import RunContext, StageFn
from patch_evidence.config import Budget, Config, ConfigError
from patch_evidence.report import schema
from patch_evidence.report.digest import report_digest
from patch_evidence.report.model import CHECK_IDS, MAX_TEXT, CheckResult
from patch_evidence.sandbox import SandboxError
from patch_evidence.workspace import GitError, Hunk
from tests.o9_support import FakeSandbox, git, make_ctx, make_repo, sha

BUGGY = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
RUNNABLE = list(CHECK_IDS[:-1])  # every check but `properties.proposed`
DISABLED = {"reason": pipeline.STAGE_DISABLED}
OUT_OF_BUDGET = {"reason": pipeline.BUDGET}
UNAVAILABLE = {"reason": pipeline.NOT_AVAILABLE}
BASE_RULES = "version: 1\nbudget:\n  total_minutes: 3\nstages: [diff, tests]\n"
HEAD_RULES = "fail_on:\n  pre_pass_tests: true\nbudget:\n  total_minutes: 99\n"


class Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeAdapter:
    """An adapter whose stages are given per check id; a missing id has no stage."""

    name = "fake"
    version = "0.0"

    def __init__(self, stages: Mapping[str, StageFn]) -> None:
        self.stages = dict(stages)

    def check(self, check_id: str) -> StageFn | None:
        return self.stages.get(check_id)


def passing(check_id: str, log: list[str] | None = None) -> StageFn:
    def run(ctx: RunContext) -> CheckResult:
        if log is not None:
            log.append(check_id)
        return CheckResult(id=check_id, status="pass")

    return run


def all_passing(log: list[str] | None = None) -> dict[str, StageFn]:
    return {check_id: passing(check_id, log) for check_id in RUNNABLE}


def context(tmp_path: Path, **options: Any) -> RunContext:
    options.setdefault("sandbox", FakeSandbox())
    return make_ctx(tmp_path, tmp_path, changes=[], hunks={}, **options)


def by_id(results: list[CheckResult]) -> dict[str, CheckResult]:
    assert [result.id for result in results] == list(CHECK_IDS)
    return {result.id: result for result in results}


def assert_left_as_found(repo: Path) -> None:
    assert git(repo, "status", "--porcelain") == ""
    assert len(git(repo, "worktree", "list").splitlines()) == 1
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "pr"


def test_o9_ac12_a_spent_budget_skips_the_stages_that_do_not_fit_and_the_run_exits_zero(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    clock = Clock(500.0)
    log: list[str] = []

    def slow_suite(ctx: RunContext) -> CheckResult:
        log.append("tests.delta")
        clock.now += 90.0  # a slow suite: longer than the whole one-minute budget
        return CheckResult(id="tests.delta", status="pass")

    adapter = FakeAdapter({**all_passing(log), "tests.delta": slow_suite})
    report: Any = pipeline.analyse(
        repo,
        base="main",
        head="pr",
        config=Config(budget=Budget(total_minutes=1.0)),
        sandbox_mode="none",
        adapter=adapter,
        clock=clock,
    )
    assert log == ["diff.units", "tests.delta"]
    checks = {check["id"]: check for check in report["checks"]}
    assert list(checks) == list(CHECK_IDS)
    assert (checks["diff.units"]["status"], checks["tests.delta"]["status"]) == ("pass", "pass")
    assert checks["tests.delta"]["duration_ms"] == 90_000
    for check_id in RUNNABLE[2:]:
        assert (checks[check_id]["status"], checks[check_id]["evidence"]) == (
            "skipped",
            {"reason": "budget"},
        )
    assert checks["properties.proposed"]["evidence"] == DISABLED
    assert report["budget"] == {"total_minutes": 1, "used_seconds": 90}
    assert report["summary"]["status"] == "pass"
    schema.validate(report)
    assert pipeline.exit_code(report) == 0
    assert_left_as_found(repo)


def test_o9_b12_run_checks_gives_one_result_per_check_in_order(tmp_path: Path) -> None:
    log: list[str] = []
    ctx = context(tmp_path)
    seen: list[RunContext] = []
    stages = all_passing(log)

    def units(got: RunContext) -> CheckResult:
        seen.append(got)
        return CheckResult(id="diff.units", status="warn", evidence={"files": 1, "units": []})

    stages["diff.units"] = units
    results = by_id(pipeline.run_checks(ctx, FakeAdapter(stages)))
    assert log == RUNNABLE[1:]  # each stage once, in check order
    assert seen == [ctx] and seen[0] is ctx
    assert results["diff.units"].status == "warn"
    assert results["diff.units"].evidence == {"files": 1, "units": []}
    assert [results[check_id].status for check_id in RUNNABLE[1:]] == ["pass"] * 5
    last = results["properties.proposed"]
    assert (last.status, last.evidence, last.duration_ms) == ("skipped", DISABLED, 0)


def test_o9_b12_run_checks_skips_the_checks_of_a_disabled_stage(tmp_path: Path) -> None:
    log: list[str] = []
    ctx = context(tmp_path, config=Config(stages=("diff", "mutation")))
    results = by_id(pipeline.run_checks(ctx, FakeAdapter(all_passing(log))))
    assert log == ["diff.units", "mutation.changed_lines"]
    for check_id in ("tests.delta", "tests.fail_to_pass", "coverage.changed_lines"):
        assert (results[check_id].status, results[check_id].evidence) == ("skipped", DISABLED)
    assert results["differential.behaviour"].evidence == DISABLED
    assert results["mutation.changed_lines"].status == "pass"


@pytest.mark.parametrize(
    ("stages", "llm", "reason"),
    [
        (("diff", "tests"), False, pipeline.STAGE_DISABLED),
        (("diff", "properties"), False, pipeline.NO_PROPERTIES),
        (("diff", "tests"), True, pipeline.NO_PROPERTIES),
    ],
)
def test_o9_b12_run_checks_never_runs_the_properties_stage(
    tmp_path: Path, stages: tuple[str, ...], llm: bool, reason: str
) -> None:
    log: list[str] = []
    adapter = FakeAdapter(all_passing(log))
    adapter.stages["properties.proposed"] = passing("properties.proposed", log)
    clock = Clock(10.0)
    ctx = context(tmp_path, config=Config(stages=stages), deadline=5.0, clock=clock)
    results = by_id(pipeline.run_checks(ctx, adapter, llm=llm))
    assert log == []  # the budget is spent, and properties has no stage in this version
    assert results["properties.proposed"].status == "skipped"
    assert results["properties.proposed"].evidence == {"reason": reason}
    assert results["diff.units"].evidence == OUT_OF_BUDGET


def test_o9_b12_run_checks_with_no_time_left_starts_nothing(tmp_path: Path) -> None:
    log: list[str] = []
    ctx = context(tmp_path, deadline=30.0, clock=Clock(30.0))
    adapter = FakeAdapter({"diff.units": passing("diff.units", log)})  # the rest: not available
    results = by_id(pipeline.run_checks(ctx, adapter))
    assert log == []
    for check_id in RUNNABLE:
        result = results[check_id]
        assert (result.status, result.evidence, result.duration_ms) == ("skipped", OUT_OF_BUDGET, 0)


def test_o9_b12_run_checks_reports_a_missing_or_unbuilt_stage_as_not_available(
    tmp_path: Path,
) -> None:
    def unbuilt(ctx: RunContext) -> CheckResult:
        raise NotImplementedError

    class Lazy(FakeAdapter):
        def check(self, check_id: str) -> StageFn | None:
            if check_id == "coverage.changed_lines":
                raise NotImplementedError("module not written yet")
            return super().check(check_id)

    log: list[str] = []
    stages = all_passing(log)
    del stages["mutation.changed_lines"]
    stages["tests.delta"] = unbuilt
    results = by_id(pipeline.run_checks(context(tmp_path), Lazy(stages)))
    for check_id in ("tests.delta", "coverage.changed_lines", "mutation.changed_lines"):
        assert (results[check_id].status, results[check_id].evidence) == ("skipped", UNAVAILABLE)
    assert log == ["diff.units", "tests.fail_to_pass", "differential.behaviour"]


def test_o9_b12_run_checks_records_a_crashing_stage_as_error_and_goes_on(tmp_path: Path) -> None:
    clock = Clock()

    def crash(ctx: RunContext) -> CheckResult:
        clock.now += 0.5
        raise RuntimeError("boom " + "x" * (2 * MAX_TEXT))

    def nothing(ctx: RunContext) -> CheckResult:
        return None  # type: ignore[return-value]

    class Broken(FakeAdapter):
        def check(self, check_id: str) -> StageFn | None:
            if check_id == "mutation.changed_lines":
                raise KeyError("no such module")
            return super().check(check_id)

    log: list[str] = []
    stages = {**all_passing(log), "tests.delta": crash, "coverage.changed_lines": nothing}
    results = by_id(pipeline.run_checks(context(tmp_path, clock=clock), Broken(stages)))
    crashed = results["tests.delta"]
    reason = str(crashed.evidence["reason"])
    assert crashed.status == "error" and list(crashed.evidence) == ["reason"]
    assert reason.startswith("RuntimeError: boom xxx") and len(reason) == MAX_TEXT
    assert crashed.duration_ms == 500
    assert results["coverage.changed_lines"].status == "error"
    assert results["mutation.changed_lines"].status == "error"
    assert str(results["mutation.changed_lines"].evidence["reason"]).startswith("KeyError: ")
    assert log == ["diff.units", "tests.fail_to_pass", "differential.behaviour"]
    assert results["differential.behaviour"].status == "pass"


def test_o9_b12_run_checks_rejects_a_result_with_another_check_id(tmp_path: Path) -> None:
    stages = {**all_passing(), "coverage.changed_lines": passing("tests.delta")}
    results = by_id(pipeline.run_checks(context(tmp_path), FakeAdapter(stages)))
    wrong = results["coverage.changed_lines"]
    assert wrong.status == "error"
    assert wrong.evidence == {"reason": "stage returned the wrong check id"}
    assert results["tests.delta"].status == "pass"


def test_o9_b12_run_checks_times_each_stage_with_the_context_clock(tmp_path: Path) -> None:
    clock = Clock(100.0)

    def units(ctx: RunContext) -> CheckResult:
        clock.now += 1.25
        return CheckResult(id="diff.units", status="pass", evidence={"files": 0}, duration_ms=7)

    stages = {**all_passing(), "diff.units": units}
    results = by_id(pipeline.run_checks(context(tmp_path, clock=clock), FakeAdapter(stages)))
    assert results["diff.units"].duration_ms == 1250
    assert results["diff.units"].evidence == {"files": 0}
    assert results["tests.delta"].duration_ms == 0


@pytest.mark.parametrize(
    "tests_stage", ["runs", "disabled", "crashes", "not available", "out of budget"]
)
def test_o9_b12_run_checks_cuts_the_network_before_any_stage_after_tests_delta(
    tmp_path: Path, tests_stage: str
) -> None:
    sandbox = FakeSandbox()
    clock = Clock()
    stages = {check_id: passing(check_id, sandbox.events) for check_id in RUNNABLE}

    def crash(ctx: RunContext) -> CheckResult:
        raise RuntimeError("the suite runner broke before it cut the network")

    def spend(ctx: RunContext) -> CheckResult:
        clock.now += 100.0
        return CheckResult(id="diff.units", status="pass")

    config = Config()
    if tests_stage == "disabled":
        config = Config(stages=("diff", "coverage", "mutation", "differential"))
    elif tests_stage == "crashes":
        stages["tests.delta"] = crash
    elif tests_stage == "not available":
        del stages["tests.delta"]
    elif tests_stage == "out of budget":
        stages["diff.units"] = spend
    ctx = context(tmp_path, sandbox=sandbox, config=config, deadline=60.0, clock=clock)
    pipeline.run_checks(ctx, FakeAdapter(stages))
    assert sandbox.events.count("network_off") == 1
    cut = sandbox.events.index("network_off")
    after_the_cut = set(sandbox.events[cut + 1 :])
    assert "diff.units" not in after_the_cut and "tests.delta" not in after_the_cut
    assert not set(RUNNABLE[2:]) & set(sandbox.events[:cut])
    if tests_stage != "out of budget":
        assert "differential.behaviour" in after_the_cut


@pytest.mark.parametrize("where", ["stage", "network_off"])
def test_o9_b12_run_checks_stops_when_the_sandbox_fails(tmp_path: Path, where: str) -> None:
    class NoCut(FakeSandbox):
        def network_off(self) -> None:
            raise SandboxError("could not disconnect the network")

    def lost(ctx: RunContext) -> CheckResult:
        raise SandboxError("the container is gone")

    log: list[str] = []
    stages = all_passing(log)
    if where == "stage":
        stages["tests.delta"] = lost
    sandbox = FakeSandbox() if where == "stage" else NoCut()
    with pytest.raises(SandboxError):
        pipeline.run_checks(context(tmp_path, sandbox=sandbox), FakeAdapter(stages))
    assert not set(RUNNABLE[2:]) & set(log)


@pytest.mark.parametrize(
    ("status", "code"), [("fail", 1), ("error", 0), ("warn", 0), ("pass", 0), ("skipped", 0)]
)
def test_o9_b12_exit_code_is_one_only_for_fail(status: str, code: int) -> None:
    report = {"summary": {"status": status, "headline": "Nothing to check"}, "checks": []}
    assert pipeline.exit_code(report) == code


def test_o9_b12_load_base_config_reads_the_merge_base_and_never_head(tmp_path: Path) -> None:
    with_rules = make_repo(
        tmp_path / "one", {"calc.py": BUGGY, ".patch-evidence.yml": BASE_RULES}, {"calc.py": FIXED}
    )
    git(with_rules, "checkout", "-q", "main")
    (with_rules / ".patch-evidence.yml").write_text(HEAD_RULES, encoding="utf-8")
    git(with_rules, "commit", "-q", "-am", "main moves on after the branch point")
    git(with_rules, "checkout", "-q", "pr")
    (with_rules / ".patch-evidence.yml").write_text(
        "stages: [diff]\n", encoding="utf-8"
    )  # uncommitted
    found = pipeline.load_base_config(with_rules, "main", "pr")
    assert found.budget.total_minutes == 3
    assert found.stages == ("diff", "tests")
    assert found.fail_on.pre_pass_tests is False

    changed_by_head = make_repo(
        tmp_path / "two",
        {"calc.py": BUGGY, ".patch-evidence.yml": BASE_RULES},
        {".patch-evidence.yml": HEAD_RULES},
    )
    assert pipeline.load_base_config(changed_by_head, "main", "pr") == found

    added_by_head = make_repo(
        tmp_path / "three", {"calc.py": BUGGY}, {".patch-evidence.yml": HEAD_RULES}
    )
    assert pipeline.load_base_config(added_by_head, "main", "pr") == Config()


def test_o9_b12_load_base_config_raises_for_a_bad_file_or_an_unknown_ref(tmp_path: Path) -> None:
    bad = make_repo(
        tmp_path / "bad",
        {"calc.py": BUGGY, ".patch-evidence.yml": "fail_on:\n  no_such_rule: true\n"},
        {"calc.py": FIXED, ".patch-evidence.yml": BASE_RULES},
    )
    with pytest.raises(ConfigError, match="no_such_rule"):
        pipeline.load_base_config(bad, "main", "pr")
    with pytest.raises(GitError):
        pipeline.load_base_config(bad, "no-such-branch", "pr")
    with pytest.raises(GitError):
        pipeline.load_base_config(bad, "main", "no-such-branch")
    with pytest.raises(ConfigError):
        pipeline.analyse(bad, base="main", head="pr", sandbox_mode="none", adapter=FakeAdapter({}))
    assert_left_as_found(bad)


def test_o9_b12_analyse_builds_a_valid_report_from_the_base_config(tmp_path: Path) -> None:
    repo = make_repo(
        tmp_path,
        {"calc.py": BUGGY, ".patch-evidence.yml": BASE_RULES},
        {"calc.py": FIXED, ".patch-evidence.yml": HEAD_RULES},
    )
    seen: list[RunContext] = []
    texts: list[str] = []

    def units(ctx: RunContext) -> CheckResult:
        seen.append(ctx)
        texts.append((ctx.base_tree / "calc.py").read_text(encoding="utf-8"))
        texts.append((ctx.head_tree / "calc.py").read_text(encoding="utf-8"))
        return CheckResult(id="diff.units", status="pass", evidence={"files": 1, "units": []})

    adapter = FakeAdapter({**all_passing(), "diff.units": units})
    report: Any = pipeline.analyse(
        repo,
        base="main",
        head="pr",
        seed=99,
        slug="octo/calc",
        pr=7,
        sandbox_mode="none",
        adapter=adapter,
        clock=Clock(1000.0),
    )
    schema.validate(report)
    assert report["report_digest"] == report_digest(report)
    assert (report["repo"], report["pr"], report["seed"]) == ("octo/calc", 7, 99)
    assert (report["base_sha"], report["head_sha"]) == (sha(repo, "main"), sha(repo, "pr"))
    assert report["sandbox"] == "none"
    assert report["budget"] == {"total_minutes": 3, "used_seconds": 0}
    assert report["vouch"] == {"present": False}
    statuses = {check["id"]: check["status"] for check in report["checks"]}
    assert list(statuses) == list(CHECK_IDS)
    assert [statuses[check_id] for check_id in RUNNABLE[:3]] == ["pass"] * 3
    assert [check["evidence"] for check in report["checks"][3:]] == [DISABLED] * 4

    (ctx,) = seen
    assert texts == [BUGGY, FIXED]
    assert ctx.config.stages == ("diff", "tests")  # base's file, not the one head brings
    assert ctx.config.fail_on.pre_pass_tests is False
    assert ("M", "calc.py") in ctx.changes
    assert list(ctx.hunks["calc.py"]) == [Hunk(start=2, count=1)]
    assert (ctx.seed, ctx.clock(), ctx.deadline) == (99, 1000.0, 1000.0 + 3 * 60)
    assert ctx.sandbox.kind == "none"
    assert not ctx.base_tree.exists() and not ctx.head_tree.exists()
    assert_left_as_found(repo)


def test_o9_b12_analyse_with_a_given_config_reads_no_config_file(tmp_path: Path) -> None:
    repo = make_repo(
        tmp_path,
        {"calc.py": BUGGY, ".patch-evidence.yml": "stages: [: not yaml"},
        {"calc.py": FIXED},
    )
    log: list[str] = []
    given = Config(stages=("diff",), budget=Budget(total_minutes=2.5))
    report: Any = pipeline.analyse(
        repo,
        base="main",
        head="pr",
        config=given,
        sandbox_mode="none",
        adapter=FakeAdapter(all_passing(log)),
    )
    assert log == ["diff.units"]
    assert report["budget"]["total_minutes"] == 2.5
    assert (report["pr"], report["seed"], report["repo"]) == (None, 1337, "local/repo")
    assert report["checks"][1]["evidence"] == DISABLED
    assert pipeline.exit_code(report) == 0


def test_o9_b12_analyse_takes_the_vouch_record_from_base_before_any_stage_runs(
    tmp_path: Path,
) -> None:
    repo = make_repo(
        tmp_path,
        {"calc.py": BUGGY, "VOUCHED.td": "alice\n"},
        {"calc.py": FIXED, "VOUCHED.td": "alice\nmallory\n"},
    )

    def vouch_for_itself(ctx: RunContext) -> CheckResult:
        (ctx.base_tree / "VOUCHED.td").write_text("alice\nmallory\n", encoding="utf-8")
        return CheckResult(id="diff.units", status="pass")

    def vouch_of(author: str | None) -> Any:
        adapter = FakeAdapter({**all_passing(), "diff.units": vouch_for_itself})
        report = pipeline.analyse(
            repo, base="main", head="pr", author=author, sandbox_mode="none", adapter=adapter
        )
        return report["vouch"]

    assert vouch_of("mallory") == {"present": True, "author": "mallory", "status": "unknown"}
    assert vouch_of("alice") == {"present": True, "author": "alice", "status": "vouched"}
    assert vouch_of(None) == {"present": True, "status": "unknown"}
    assert_left_as_found(repo)


@pytest.mark.parametrize("failure", [SandboxError("the container is gone"), KeyboardInterrupt()])
def test_o9_b12_analyse_leaves_the_repository_as_it_found_it_when_a_run_dies(
    tmp_path: Path, failure: BaseException
) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    trees: list[Path] = []

    def die(ctx: RunContext) -> CheckResult:
        trees.extend([ctx.base_tree, ctx.head_tree])
        (ctx.head_tree / "calc.py").write_text("left dirty\n", encoding="utf-8")
        raise failure

    adapter = FakeAdapter({**all_passing(), "tests.delta": die})
    with pytest.raises(type(failure)):
        pipeline.analyse(repo, base="main", head="pr", sandbox_mode="none", adapter=adapter)
    assert len(trees) == 2 and not any(tree.exists() for tree in trees)
    assert_left_as_found(repo)
    with pytest.raises(GitError):
        pipeline.analyse(repo, base="main", head="gone", sandbox_mode="none", adapter=adapter)
    assert_left_as_found(repo)
