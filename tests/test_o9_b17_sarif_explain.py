"""Bead B17, SARIF output and the `explain` texts."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from patch_evidence.explain import UnknownCheck, explain
from patch_evidence.report import render_sarif
from patch_evidence.report.model import CHECK_IDS, MAX_TEXT
from tests.o9_support import sample_checks, sample_report

STATUSES = ("pass", "warn", "fail", "skipped", "error")
EXPLAINED: dict[str, tuple[tuple[str, ...], str, tuple[str, ...]]] = {
    "diff.units": (("pass", "skipped", "error"), "none", ("function",)),
    "tests.delta": (
        ("pass", "warn", "fail", "skipped", "error"),
        "new_test_failures",
        ("base", "head", "flaky"),
    ),
    "tests.fail_to_pass": (
        ("pass", "warn", "fail", "skipped", "error"),
        "pre_pass_tests",
        ("base", "head"),
    ),
    "coverage.changed_lines": (
        ("pass", "warn", "fail", "skipped", "error"),
        "changed_line_coverage_below",
        ("changed lines",),
    ),
    "mutation.changed_lines": (
        ("pass", "warn", "fail", "skipped", "error"),
        "mutation_score_below",
        ("mutant",),
    ),
    "differential.behaviour": (("pass", "warn", "skipped", "error"), "none", ("input",)),
    "properties.proposed": (("skipped",), "none", ("not in this version",)),
}


def _one(check_id: str, status: str, evidence: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "status": status, "duration_ms": 1, "evidence": evidence}


def _run(report: dict[str, Any]) -> dict[str, Any]:
    sarif = render_sarif.render(report)
    runs: Any = sarif["runs"]
    assert isinstance(runs, list) and len(runs) == 1
    return runs[0]


def _results(report: dict[str, Any], rule: str | None = None) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = _run(report)["results"]
    return [r for r in results if rule is None or r["ruleId"] == rule]


def _place(result: dict[str, Any]) -> tuple[str, int, int | None]:
    (location,) = result["locations"]
    physical = location["physicalLocation"]
    assert physical["artifactLocation"]["uriBaseId"] == "%SRCROOT%"
    region = physical["region"]
    return physical["artifactLocation"]["uri"], region["startLine"], region.get("endLine")


def _measures(check_id: str) -> str:
    line = explain(check_id).splitlines()[1]
    assert line.startswith("Measures: ")
    return line.removeprefix("Measures: ")


def test_o9_b17_sarif_is_one_run_of_the_tool_and_plain_json() -> None:
    report = sample_report()
    before = copy.deepcopy(report)
    sarif = render_sarif.render(report)
    assert list(sarif) == ["$schema", "version", "runs"]
    assert sarif["$schema"] == render_sarif.SARIF_SCHEMA
    assert sarif["version"] == render_sarif.SARIF_VERSION == "2.1.0"
    run = _run(report)
    assert set(run) == {"tool", "results"}
    assert set(run["tool"]) == {"driver"}
    driver = run["tool"]["driver"]
    assert set(driver) == {"name", "version", "rules"}
    assert (driver["name"], driver["version"]) == ("patch-evidence", "0.1.0")
    assert json.loads(json.dumps(sarif)) == sarif
    assert render_sarif.render(report) == sarif
    assert report == before


def test_o9_b17_sarif_has_one_rule_for_each_check_with_what_it_measures() -> None:
    report = sample_report()
    report["checks"].append(_one("lint.style", "warn", {"problems": 3}))
    report["checks"].append(_one("tests.delta", "skipped", {"reason": "listed twice"}))
    rules = _run(report)["tool"]["driver"]["rules"]
    assert [rule["id"] for rule in rules] == [*CHECK_IDS, "lint.style"]
    for rule in rules[:-1]:
        assert rule == {"id": rule["id"], "shortDescription": {"text": _measures(rule["id"])}}
    assert rules[-1] == {"id": "lint.style", "shortDescription": {"text": "lint.style"}}


def test_o9_b17_sarif_results_of_the_sample_report() -> None:
    results = _results(sample_report())
    assert [(r["ruleId"], r["level"]) for r in results] == [
        ("tests.fail_to_pass", "warning"),
        ("coverage.changed_lines", "warning"),
        ("mutation.changed_lines", "warning"),
        ("differential.behaviour", "note"),
    ]
    pre_pass, uncovered, survivor, changed = results
    assert set(pre_pass) == {"ruleId", "level", "message"}
    assert "tests.test_calc::test_twice" in pre_pass["message"]["text"]
    assert "already passes on base" in pre_pass["message"]["text"]
    assert _place(uncovered) == ("src/calc.py", 40, 42)
    assert "40-42" in uncovered["message"]["text"]
    assert _place(survivor) == ("src/calc.py", 42, None)
    assert "cmp:<→<=" in survivor["message"]["text"]
    assert _place(changed) == ("src/calc.py", 1, 4)
    for part in ("calc.add", "a=0, b=1", "-1 on base", "1 on head"):
        assert part in changed["message"]["text"]
    for result in results:
        assert set(result) <= {"ruleId", "level", "message", "locations"}
        assert set(result["message"]) == {"text"}


@pytest.mark.parametrize(
    ("check_id", "evidence", "count"),
    [
        ("tests.delta", {"new_failures": ["t::a", "t::b"], "flaky": ["t::c"]}, 2),
        (
            "tests.fail_to_pass",
            {
                "tests": [
                    {"id": "t::a", "verdict": "pre_pass"},
                    {"id": "t::b", "verdict": "valid"},
                    {"id": "t::c", "verdict": "broken"},
                    {"id": "t::d", "verdict": "error"},
                ]
            },
            1,
        ),
        ("coverage.changed_lines", {"uncovered": [{"file": "a.py", "lines": [1, 2]}]}, 1),
        (
            "mutation.changed_lines",
            {"survivors": [{"file": "a.py", "line": 3, "operator": "ret:x→None"}]},
            1,
        ),
    ],
)
def test_o9_b17_sarif_level_is_error_only_when_the_check_failed(
    check_id: str, evidence: dict[str, Any], count: int
) -> None:
    for status, level in (("fail", "error"), ("warn", "warning"), ("pass", "warning")):
        found = dict(evidence, fail_on=["pre_pass_tests"]) if status == "fail" else dict(evidence)
        results = _results(sample_report(checks=[_one(check_id, status, found)]))
        assert [(r["ruleId"], r["level"]) for r in results] == [(check_id, level)] * count
    for status in ("skipped", "error"):
        quiet = sample_report(checks=[_one(check_id, status, {**evidence, "reason": "budget"})])
        assert _results(quiet) == []
        assert [rule["id"] for rule in _run(quiet)["tool"]["driver"]["rules"]] == [check_id]


def test_o9_b17_sarif_test_results_have_no_location_and_name_the_test() -> None:
    delta = {"new_failures": ["tests.test_b::test_two", "tests.test_a::test_one"], "fixed": ["x"]}
    judged = {
        "tests": [
            {"id": "tests.test_z::test_new", "verdict": "pre_pass"},
            {"id": "tests.test_c::test_new", "verdict": "pre_pass"},
        ]
    }
    report = sample_report(
        checks=[_one("tests.delta", "warn", delta), _one("tests.fail_to_pass", "warn", judged)]
    )
    results = _results(report)
    assert all("locations" not in result for result in results)
    texts = [result["message"]["text"] for result in results]
    order = ["tests.test_a::test_one", "tests.test_b::test_two"]
    order += ["tests.test_c::test_new", "tests.test_z::test_new"]
    assert len(texts) == 4
    assert all(test_id in text for test_id, text in zip(order, texts, strict=True))
    assert all("fails on head" in text for text in texts[:2])


def test_o9_b17_sarif_results_are_sorted_by_file_then_line() -> None:
    uncovered = [
        {"file": "src/b.py", "lines": [9, 9]},
        {"file": "src/a.py", "lines": [50, 60]},
        {"file": "src/a.py", "lines": [7, 8]},
    ]
    survivors = [
        {"file": "src/b.py", "line": 2, "operator": "cmp:==→!="},
        {"file": "src/a.py", "line": 30, "operator": "bool:and→or"},
        {"file": "src/a.py", "line": 4, "operator": "const:0→1"},
        {"file": "src/a.py", "line": 4, "operator": "arith:+→-"},
    ]
    report = sample_report(
        checks=[
            _one("mutation.changed_lines", "warn", {"survivors": survivors}),
            _one("coverage.changed_lines", "warn", {"uncovered": uncovered}),
        ]
    )
    results = _results(report)
    assert [r["ruleId"] for r in results] == ["mutation.changed_lines"] * 4 + [
        "coverage.changed_lines"
    ] * 3
    assert [_place(r) for r in results] == [
        ("src/a.py", 4, None),
        ("src/a.py", 4, None),
        ("src/a.py", 30, None),
        ("src/b.py", 2, None),
        ("src/a.py", 7, 8),
        ("src/a.py", 50, 60),
        ("src/b.py", 9, 9),
    ]
    assert "arith:+→-" in results[0]["message"]["text"]
    assert "const:0→1" in results[1]["message"]["text"]


def test_o9_b17_sarif_behaviour_changes_are_notes_placed_by_the_changed_unit() -> None:
    checks = sample_checks()
    checks[0]["evidence"]["units"] = [
        {"file": "src/calc.py", "name": "calc.add", "kind": "function", "lines": [1, 4]},
        {"file": "src/pkg/acc.py", "name": "pkg.acc.Acc.add", "kind": "method", "lines": [10, 19]},
    ]
    checks[5]["evidence"]["units"] = [
        {"name": "calc.same", "outcome": "same", "diverged": False, "examples": []},
        {
            "name": "calc.skip",
            "outcome": "skipped",
            "diverged": False,
            "examples": [],
            "reason": "x",
        },
        {
            "name": "pkg.acc.Acc.add",
            "outcome": "diverged",
            "diverged": True,
            "examples": [
                {"input": "self=Acc(), n=2", "base": "2", "head": "raises builtins.ValueError"},
                {"input": "self=Acc(), n=3", "base": "3", "head": "4"},
            ],
        },
        {"name": "calc.gone", "outcome": "diverged", "diverged": True, "examples": []},
    ]
    results = _results(sample_report(checks=checks), "differential.behaviour")
    assert [r["level"] for r in results] == ["note", "note"]
    unplaced, placed = results
    assert "locations" not in unplaced
    assert "calc.gone" in unplaced["message"]["text"]
    assert _place(placed) == ("src/pkg/acc.py", 10, 19)
    for part in ("pkg.acc.Acc.add", "self=Acc(), n=2", "2 on base", "raises builtins.ValueError"):
        assert part in placed["message"]["text"]
    assert "n=3" not in placed["message"]["text"]


@pytest.mark.parametrize(
    ("file", "uri"),
    [
        ("src/calc.py", "src/calc.py"),
        ("src/my file.py", "src/my%20file.py"),
        ("src/é.py", "src/%C3%A9.py"),
        ("C:/Users/x.py", "C%3A/Users/x.py"),
        ("file:///etc/passwd", "file%3A///etc/passwd"),
        ("a/..b/c.py", "a/..b/c.py"),
        ("src/a#b?c.py", "src/a%23b%3Fc.py"),
        ("/etc/passwd", None),
        ("../outside.py", None),
        ("src/../../outside.py", None),
        ("src/..", None),
        ("src\\calc.py", None),
        ("", None),
    ],
)
def test_o9_b17_sarif_uris_are_relative_and_unsafe_paths_get_no_location(
    file: str, uri: str | None
) -> None:
    checks = [
        _one("coverage.changed_lines", "warn", {"uncovered": [{"file": file, "lines": [3, 5]}]}),
        _one(
            "mutation.changed_lines",
            "warn",
            {"survivors": [{"file": file, "line": 3, "operator": "cmp:<→<="}]},
        ),
    ]
    results = _results(sample_report(checks=checks))
    assert [r["ruleId"] for r in results] == ["coverage.changed_lines", "mutation.changed_lines"]
    for result, end in zip(results, (5, None), strict=True):
        if uri is None:
            assert "locations" not in result
        else:
            assert _place(result) == (uri, 3, end)
            assert not uri.startswith("/") and ":" not in uri


def test_o9_b17_sarif_messages_are_clipped_and_empty_reports_give_empty_lists() -> None:
    long_id = "tests.test_calc::test_" + "x" * 600
    report = sample_report(checks=[_one("tests.delta", "warn", {"new_failures": [long_id]})])
    (result,) = _results(report)
    text = result["message"]["text"]
    assert len(text) == MAX_TEXT and text.endswith("…")
    assert "tests.test_calc::test_xxx" in text
    empty = _run(sample_report(checks=[]))
    assert empty["results"] == [] and empty["tool"]["driver"]["rules"] == []
    clean = [_one(check_id, "pass", {}) for check_id in CHECK_IDS]
    assert _results(sample_report(checks=clean)) == []


@pytest.mark.parametrize("check_id", CHECK_IDS)
def test_o9_b17_explain_says_what_is_measured_the_statuses_and_the_fail_on_key(
    check_id: str,
) -> None:
    statuses, fail_on, words = EXPLAINED[check_id]
    text = explain(check_id)
    assert text.endswith("\n") and not text.endswith("\n\n")
    lines = text.splitlines()
    assert len(lines) == 4 + len(statuses) <= 25
    assert lines[0] == check_id
    assert lines[1].startswith("Measures: ") and len(lines[1]) > len("Measures: ") + 10
    assert lines[2] == "Statuses:"
    listed = lines[3:-1]
    assert [line.split(":")[0] for line in listed] == [f"  {status}" for status in statuses]
    assert all(len(line.split(": ", 1)[1].strip()) > 10 for line in listed)
    assert lines[-1] == f"fail_on: {fail_on}"
    if fail_on != "none":
        (fail_line,) = [line for line in listed if line.startswith("  fail: ")]
        assert fail_on in fail_line
    assert all(word in text.lower() for word in words)
    assert all(len(line) <= 120 and line == line.rstrip() for line in lines)
    assert all(32 <= ord(char) < 127 and char not in "<>`" for line in lines for char in line)
    assert explain(check_id) == text


def test_o9_b17_explain_covers_exactly_the_seven_checks() -> None:
    texts = {check_id: explain(check_id) for check_id in CHECK_IDS}
    assert set(texts) == set(EXPLAINED)
    assert len(set(texts.values())) == len(CHECK_IDS)
    measures = {_measures(check_id) for check_id in CHECK_IDS}
    assert len(measures) == len(CHECK_IDS)
    keys = [text.splitlines()[-1].removeprefix("fail_on: ") for text in texts.values()]
    assert sorted(key for key in keys if key != "none") == [
        "changed_line_coverage_below",
        "mutation_score_below",
        "new_test_failures",
        "pre_pass_tests",
    ]


@pytest.mark.parametrize(
    "check_id",
    ["", "nope.nope", "tests", "TESTS.DELTA", "tests.delta ", " tests.delta", "tests.delta\n", "*"],
)
def test_o9_b17_explain_rejects_an_unknown_id(check_id: str) -> None:
    with pytest.raises(UnknownCheck) as caught:
        explain(check_id)
    assert isinstance(caught.value, KeyError)
    assert caught.value.args == (check_id,)
