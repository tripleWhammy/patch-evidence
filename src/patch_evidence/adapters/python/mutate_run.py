"""`mutation.changed_lines`: run each mutant against the tests that cover its line."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from typing import Literal

from patch_evidence import treefs
from patch_evidence.adapters.base import Outcome, RunContext, time_left
from patch_evidence.adapters.python import mutate
from patch_evidence.adapters.python import tests as suite
from patch_evidence.adapters.python.mutate import Mutant
from patch_evidence.report.model import CheckResult, Status, clip

CHECK_ID = "mutation.changed_lines"
MutantResult = Literal["killed", "survived", "timeout"]
MIN_TIMEOUT_S = 10.0
MAX_SURVIVORS = 50


def mutant_timeout(covering_seconds: float) -> float:
    return max(MIN_TIMEOUT_S, 3 * covering_seconds)


def covering_tests(ctx: RunContext, mutant: Mutant) -> list[str]:
    coverage = ctx.shared.coverage
    if coverage is None:
        return []
    return sorted(coverage.covered.get(mutant.file, {}).get(mutant.line, ()))


def _restore(ctx: RunContext, file: str, original: bytes) -> None:
    try:
        treefs.write_bytes(ctx.head_tree, file, original)
    except IsADirectoryError:
        # The tests put a folder where the file was: it is below the tree, so it may go.
        treefs.remove(ctx.head_tree, file)
        treefs.write_bytes(ctx.head_tree, file, original)


def _broke(before: Mapping[str, Outcome], after: Mapping[str, Outcome]) -> bool:
    """Whether a test that passed on the unmutated head fails, or can no longer be collected.

    A module or class that pytest cannot collect is reported under its own id (``tests.test_calc``
    or ``tests.test_calc::TestAdd``), not under the ids of the tests in it. It counts when a test
    in it passed before.
    """
    passed = {test_id for test_id, outcome in before.items() if outcome == "pass"}
    for test_id, outcome in after.items():
        if outcome not in ("fail", "error"):
            continue
        if test_id in passed:
            return True
        if test_id not in before:
            inside = test_id.replace("::", ".") + "."
            if any(known.replace("::", ".").startswith(inside) for known in passed):
                return True
    return False


def run_mutant(
    ctx: RunContext, mutant: Mutant, tests: Collection[str], timeout: float
) -> MutantResult:
    if not tests:
        return "survived"
    # The tests are untrusted and may still be running (a container outlives each command): every
    # access goes through `treefs`, which follows no link in any component and replaces the file
    # by renaming a new one over it rather than writing through whatever is at the name.
    original = treefs.read_bytes(ctx.head_tree, mutant.file)
    try:
        treefs.write_bytes(ctx.head_tree, mutant.file, mutant.source.encode("utf-8"))
        run = suite.run_suite(
            ctx.head_tree, ctx.config, ctx.sandbox, timeout=timeout, select=sorted(tests)
        )
    finally:
        _restore(ctx, mutant.file, original)
    if run.reason == "timeout":
        return "timeout"
    if run.reason == suite.NOT_STARTED:
        raise RuntimeError(f"the tests could not start: {run.reason}")
    head_run = ctx.shared.head_run
    before: Mapping[str, Outcome] = head_run.outcomes if head_run else {}
    if run.ran:
        return "killed" if _broke(before, run.outcomes) else "survived"
    # The mutant stopped pytest before it could report, which it did on the unmutated head.
    return "killed" if "pass" in before.values() else "survived"


def summarise(
    results: Sequence[tuple[Mutant, MutantResult]],
    candidates: int,
    threshold: float | None = None,
) -> CheckResult:
    counts = Counter(result for _, result in results)
    killed, survived = counts["killed"], counts["survived"]
    decided = killed + survived
    score = round(100 * killed / decided, 1) if decided else None
    survivors: list[dict[str, object]] = [
        {"file": clip(m.file), "line": m.line, "operator": clip(m.operator)}
        for m, result in results
        if result == "survived"
    ]
    evidence: dict[str, object] = {
        "candidates": candidates,
        "total": len(results),
        "killed": killed,
        "survived": survived,
        "timeout": counts["timeout"],
        "score": score,
        "mutants": [
            {
                "file": clip(m.file),
                "line": m.line,
                "column": m.column,
                "operator": clip(m.operator),
                "result": result,
            }
            for m, result in results
        ],
        "survivors": survivors[:MAX_SURVIVORS],
    }
    if len(survivors) > MAX_SURVIVORS:
        evidence["truncated"] = True
    status: Status = "pass"
    if not results:
        status = "skipped"
        evidence["reason"] = "no mutants in changed lines"
    elif threshold is not None and score is not None and score < threshold:
        status = "fail"
        evidence["fail_on"] = ["mutation_score_below"]
    elif survived:
        status = "warn"
    return CheckResult(CHECK_ID, status, evidence)


def stage(ctx: RunContext) -> CheckResult:
    if ctx.shared.coverage is None:
        return CheckResult(CHECK_ID, "skipped", {"reason": "coverage stage did not run"})
    found = mutate.candidates(ctx.head_tree, ctx.hunks, ctx.config.src)
    picked = mutate.sample(found, ctx.config.budget.max_mutants, ctx.seed)
    head_run = ctx.shared.head_run
    limit = mutant_timeout(head_run.duration_s if head_run else 0.0)
    results: list[tuple[Mutant, MutantResult]] = []
    out_of_time = False
    for mutant in picked:
        left = time_left(ctx)
        if left <= 0:
            out_of_time = True
            break
        tests = covering_tests(ctx, mutant)
        results.append((mutant, run_mutant(ctx, mutant, tests, min(limit, left))))
    check = summarise(results, len(found), ctx.config.fail_on.mutation_score_below)
    if out_of_time:
        check.evidence["truncated"] = True
        check.evidence["reason"] = "budget"
    return check
