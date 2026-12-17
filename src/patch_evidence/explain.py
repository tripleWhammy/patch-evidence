"""`patch-evidence explain <check-id>`: what a check measures, its statuses and its `fail_on` keys."""

from __future__ import annotations

from collections.abc import Mapping

from patch_evidence.report.model import CHECK_IDS

_STATUS_ORDER = ("pass", "warn", "fail", "skipped", "error")


class UnknownCheck(KeyError):
    """No check has this id."""


# check id -> (what it measures, {status: when}, fail_on key or "none")
_TEXTS: Mapping[str, tuple[str, Mapping[str, str], str]] = {
    "diff.units": (
        "The functions, methods and classes that the change touches, each with its file and lines.",
        {
            "pass": "The changed code was split into units and listed in the evidence.",
            "skipped": "The stage is disabled, or the adapter has no support for these files.",
            "error": "The tool could not read the changed files; the reason is in the evidence.",
        },
        "none",
    ),
    "tests.delta": (
        "Which tests pass on base and fail on head, which now pass, and which are flaky.",
        {
            "pass": "No test that passes on base fails on head.",
            "warn": "A test fails on head but not on base, and new_test_failures is not enabled.",
            "fail": "A test passes on base and fails on head, and new_test_failures is enabled.",
            "skipped": "The stage is disabled, not available or out of time budget.",
            "error": "The test suite could not be run on base or head.",
        },
        "new_test_failures",
    ),
    "tests.fail_to_pass": (
        "Whether each test added by the change fails on base and passes on head.",
        {
            "pass": "Every new test fails on base and passes on head.",
            "warn": "A new test already passes on base, or is broken, and pre_pass_tests is off.",
            "fail": "A new test already passes on base, and pre_pass_tests is enabled.",
            "skipped": "The change adds no tests, or the stage is disabled or out of time budget.",
            "error": "The new tests could not be run on base or head.",
        },
        "pre_pass_tests",
    ),
    "coverage.changed_lines": (
        "The share of changed lines that the tests run, and the changed lines that no test runs.",
        {
            "pass": "The share of changed lines run by tests meets the threshold, if one is set.",
            "warn": "Some changed lines are not run, and changed_line_coverage_below is not set.",
            "fail": "Changed line coverage is under the changed_line_coverage_below threshold.",
            "skipped": "The stage is disabled, not available or out of time budget.",
            "error": "Coverage could not be measured; the reason is in the evidence.",
        },
        "changed_line_coverage_below",
    ),
    "mutation.changed_lines": (
        "How many small mutant changes to the changed lines the tests catch, and which survive.",
        {
            "pass": "The mutation score meets the threshold, if one is set.",
            "warn": "Some mutants survive the tests, and mutation_score_below is not set.",
            "fail": "The mutation score is under the mutation_score_below threshold.",
            "skipped": "The stage is disabled, not available or out of time budget.",
            "error": "The mutants could not be run; the reason is in the evidence.",
        },
        "mutation_score_below",
    ),
    "differential.behaviour": (
        "Whether changed functions give other results on head than on base for generated input.",
        {
            "pass": "No changed function gave a different result for the same input.",
            "warn": "At least one changed function gave a different result for the same input.",
            "skipped": "The stage is disabled, not available or out of time budget.",
            "error": "The worker could not run the functions; the reason is in the evidence.",
        },
        "none",
    ),
    "properties.proposed": (
        "Properties that could be proposed for the changed code; reserved for a later version.",
        {
            "skipped": "This check is not in this version and is always skipped.",
        },
        "none",
    ),
}

assert tuple(_TEXTS) == CHECK_IDS


def explain(check_id: str) -> str:
    """The text for `check_id`; `UnknownCheck` for any other string."""
    entry = _TEXTS.get(check_id)
    if entry is None:
        raise UnknownCheck(check_id)
    measures, statuses, fail_on = entry
    lines = [check_id, f"Measures: {measures}", "Statuses:"]
    lines.extend(
        f"  {status}: {statuses[status]}" for status in _STATUS_ORDER if status in statuses
    )
    lines.append(f"fail_on: {fail_on}")
    return "".join(f"{line}\n" for line in lines)


def measures_of(check_id: str) -> str | None:
    """The sentence of the `Measures:` line, or None for an id this module does not know."""
    entry = _TEXTS.get(check_id)
    return None if entry is None else entry[0]
