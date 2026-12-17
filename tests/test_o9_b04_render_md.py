"""Bead B04, the Markdown comment `evidence.md`."""

from __future__ import annotations

import copy
import itertools
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from patch_evidence.report.digest import report_digest
from patch_evidence.report.render_md import MARKER, MAX_LINES, escape, render
from tests.o9_support import sample_checks, sample_report

GOLDEN = Path(__file__).resolve().parent / "golden" / "o9_b04_sample.md"
PAYLOAD = "<b>zz</b> |`x`\n# [a](javascript:x)"
ESCAPED = "&lt;b&gt;zz&lt;/b&gt; \\|\\`x\\` \\# \\[a\\]\\(javascript:x\\)"


def _check(report: dict[str, Any], check_id: str) -> dict[str, Any]:
    (found,) = [c for c in report["checks"] if c["id"] == check_id]
    return found


def _sealed(report: dict[str, Any]) -> dict[str, Any]:
    report["report_digest"] = report_digest(report)
    return report


def _footer(report: dict[str, Any]) -> str:
    return (
        f"Base `{report['base_sha'][:10]}`, head `{report['head_sha'][:10]}`. "
        f"Digest `{report['report_digest']}`."
    )


def _one(check_id: str, status: str, evidence: dict[str, Any]) -> dict[str, Any]:
    return {"id": check_id, "status": status, "duration_ms": 1, "evidence": evidence}


def _rows(lines: list[str], check_id: str) -> list[str]:
    """The table rows of one check's details block, header and separator left out."""
    (start,) = [
        n for n, line in enumerate(lines) if line.startswith(f"<details><summary><code>{check_id}<")
    ]
    end = lines.index("</details>", start)
    table = [line for line in lines[start + 1 : end] if line]
    return table[2:]


def test_o9_b04_sample_report_renders_as_the_golden_file() -> None:
    report = sample_report()
    before = copy.deepcopy(report)
    text = render(report)
    golden = GOLDEN.read_text(encoding="utf-8")
    assert text == golden
    assert report == before
    assert render(report) == text
    assert text.startswith(MARKER + "\n") and text.endswith(".\n") and not text.endswith("\n\n")
    assert len(text.splitlines()) == 37 <= MAX_LINES


def test_o9_b04_sixty_tests_and_seven_checks_fit_with_summary_and_footer() -> None:
    report = sample_report()
    _check(report, "tests.fail_to_pass")["evidence"]["tests"] = [
        {"id": f"tests.test_calc::test_case{n}", "verdict": "valid"} for n in range(60)
    ]
    _sealed(report)
    lines = render(report).splitlines()
    assert len(lines) == MAX_LINES == 40
    assert lines[0] == MARKER
    assert lines[1].startswith("**Patch Evidence: warn.** 1/2 new tests fail on base")
    assert lines[-2:] == ["", _footer(report)]
    for check in report["checks"]:
        named = [line for line in lines if f"`{check['id']}`" in line or f">{check['id']}<" in line]
        assert len(named) == 1, check["id"]
    rows = _rows(lines, "tests.fail_to_pass")
    assert rows == [
        "| tests.test\\_calc::test\\_case0 | fails on base, passes on head |",
        "| tests.test\\_calc::test\\_case1 | fails on base, passes on head |",
        "| tests.test\\_calc::test\\_case2 | fails on base, passes on head |",
        "| tests.test\\_calc::test\\_case3 | fails on base, passes on head |",
        "| and 56 more | see evidence.json |",
    ]
    assert _rows(lines, "coverage.changed_lines") == ["| src/calc.py | 40-42 |"]
    assert _rows(lines, "mutation.changed_lines") == ["| src/calc.py | 42 | cmp:&lt;→&lt;= |"]
    assert _rows(lines, "differential.behaviour") == ["| calc.add | a=0, b=1 | -1 | 1 |"]
    assert not any(a == "" and b == "" for a, b in itertools.pairwise(lines))


def test_o9_b04_one_long_table_takes_every_spare_line() -> None:
    tests = [{"id": f"t::<img src=x onerror=alert(1)>|{n}", "verdict": "valid"} for n in range(60)]
    evidence = {"tests": tests, "valid": 60, "pre_pass": 0, "broken": 0, "error": 0}
    report = sample_report(checks=[_one("tests.fail_to_pass", "pass", evidence)])
    lines = render(report).splitlines()
    assert len(lines) == MAX_LINES
    assert lines[2] == (
        "<details><summary><code>tests.fail_to_pass</code> pass: "
        "60 of 60 new or changed tests fail on base and pass on head</summary>"
    )
    assert lines[3:6] == ["", "| Test | Result |", "|---|---|"]
    rows = _rows(lines, "tests.fail_to_pass")
    assert len(rows) == 30
    assert rows[0] == (
        "| t::&lt;img src=x onerror=alert\\(1\\)&gt;\\|0 | fails on base, passes on head |"
    )
    assert rows[-1] == "| and 31 more | see evidence.json |"
    assert lines[-4:] == ["", "</details>", "", _footer(report)]
    assert "<img" not in "\n".join(lines)


def test_o9_b04_rows_are_shared_out_one_at_a_time_in_check_order() -> None:
    checks = sample_checks()
    coverage = {
        "percent": 0.0,
        "changed": 90,
        "covered": 0,
        "uncovered": [{"file": "src/calc.py", "lines": [3 * n + 1, 3 * n + 3]} for n in range(30)],
    }
    survivors = [{"file": "src/calc.py", "line": n + 1, "operator": "arith:+→-"} for n in range(30)]
    mutation = {"candidates": 30, "total": 30, "killed": 0, "survived": 30, "survivors": survivors}
    report = sample_report(
        checks=[
            checks[0],
            _one("coverage.changed_lines", "warn", coverage),
            _one("mutation.changed_lines", "warn", mutation),
        ]
    )
    lines = render(report).splitlines()
    assert len(lines) == MAX_LINES
    assert lines[2] == "- `diff.units` pass"
    covered, mutated = (
        _rows(lines, "coverage.changed_lines"),
        _rows(lines, "mutation.changed_lines"),
    )
    assert covered[:2] == ["| src/calc.py | 1-3 |", "| src/calc.py | 4-6 |"]
    assert covered[-1] == "| and 19 more | see evidence.json |"
    assert len(covered) == 11 + 1
    assert mutated[0] == "| src/calc.py | 1 | arith:+→- |"
    assert mutated[-1] == "| and 20 more | see evidence.json |  |"
    assert len(mutated) == 10 + 1
    assert lines[-1] == _footer(report)


def test_o9_b04_a_table_with_no_room_becomes_a_bullet_with_its_numbers() -> None:
    later = [_one(f"later.check_{chr(97 + n)}", "pass", {}) for n in range(25)]
    ranges = [{"file": "src/calc.py", "lines": [n, n]} for n in (5, 7, 9)]
    coverage = {"percent": 0.0, "changed": 3, "covered": 0, "uncovered": ranges}
    survivors = [{"file": "src/calc.py", "line": n, "operator": "ret:x→None"} for n in (5, 7, 9)]
    mutation = {"candidates": 3, "total": 3, "killed": 0, "survived": 3, "survivors": survivors}
    report = sample_report(
        checks=[
            *later,
            _one("coverage.changed_lines", "warn", coverage),
            _one("mutation.changed_lines", "warn", mutation),
        ]
    )
    lines = render(report).splitlines()
    assert len(lines) == MAX_LINES
    assert lines[2:27] == [f"- `later.check_{chr(97 + n)}` pass" for n in range(25)]
    assert _rows(lines, "coverage.changed_lines") == [
        "| src/calc.py | 5-5 |",
        "| src/calc.py | 7-7 |",
        "| src/calc.py | 9-9 |",
    ]
    assert lines[-5:] == [
        "</details>",
        "",
        "- `mutation.changed_lines` warn: 3 of 3 mutants survived",
        "",
        _footer(report),
    ]


def _in_headline(report: dict[str, Any], text: str) -> None:
    report["summary"]["headline"] = f"Nothing to check {text}"


def _in_vouch(report: dict[str, Any], text: str) -> None:
    report["vouch"] = {"present": True, "author": text, "status": "unknown"}


def _in_delta(report: dict[str, Any], text: str) -> None:
    evidence = _check(report, "tests.delta")["evidence"]
    evidence["new_failures"] = [f"new {text}"]
    evidence["flaky"] = [f"flaky {text}"]
    del report["checks"][4:]


def _in_fail_to_pass(report: dict[str, Any], text: str) -> None:
    tests = _check(report, "tests.fail_to_pass")["evidence"]["tests"]
    tests[0]["id"] = text
    tests[1]["verdict"] = text


def _in_coverage(report: dict[str, Any], text: str) -> None:
    _check(report, "coverage.changed_lines")["evidence"]["uncovered"][0]["file"] = text


def _in_mutation(report: dict[str, Any], text: str) -> None:
    survivor = _check(report, "mutation.changed_lines")["evidence"]["survivors"][0]
    survivor["file"] = f"file {text}"
    survivor["operator"] = f"operator {text}"


def _in_differential(report: dict[str, Any], text: str) -> None:
    unit = _check(report, "differential.behaviour")["evidence"]["units"][0]
    unit["name"] = f"name {text}"
    unit["examples"] = [{"input": f"in {text}", "base": f"base {text}", "head": f"head {text}"}]


def _in_reasons(report: dict[str, Any], text: str) -> None:
    _check(report, "properties.proposed")["evidence"]["reason"] = f"skipped {text}"
    report["checks"][0] = _one("diff.units", "error", {"reason": f"error {text}"})
    report["checks"].append(_one("later.check", "warn", {"reason": f"later {text}"}))


def test_o9_b04_every_string_from_the_report_is_escaped() -> None:
    places: list[tuple[Callable[[dict[str, Any], str], None], int]] = [
        (_in_headline, 1),
        (_in_vouch, 1),
        (_in_delta, 2),
        (_in_fail_to_pass, 2),
        (_in_coverage, 1),
        (_in_mutation, 2),
        (_in_differential, 4),
        (_in_reasons, 3),
    ]
    assert escape(PAYLOAD) == ESCAPED
    for place, times in places:
        clean, hostile = sample_report(), sample_report()
        place(clean, "zzplainzz")
        place(hostile, PAYLOAD)
        clean["report_digest"] = hostile["report_digest"] = "sha256:" + "0" * 64
        expected = render(clean)
        text = render(hostile)
        assert expected.count("zzplainzz") == times, place.__name__
        assert text == expected.replace("zzplainzz", ESCAPED), place.__name__
        assert "<b>" not in text and "`x`" not in text and "\n# " not in text, place.__name__
        assert len(text.splitlines()) <= MAX_LINES, place.__name__


@pytest.mark.parametrize(
    ("vouch", "line"),
    [
        (
            {"present": True, "author": "octocat", "status": "vouched"},
            "Vouch: @octocat is vouched.",
        ),
        (
            {"present": True, "author": "mallory", "status": "denounced"},
            "Vouch: @mallory is denounced.",
        ),
        (
            {"present": True, "author": "new-user", "status": "unknown"},
            "Vouch: @new-user is unknown.",
        ),
        ({"present": True, "status": "unknown"}, "Vouch: author is unknown."),
    ],
)
def test_o9_b04_vouch_line_follows_the_summary_line(vouch: dict[str, Any], line: str) -> None:
    plain = render(sample_report()).splitlines()
    lines = render(sample_report(vouch=vouch)).splitlines()
    assert lines[2] == line
    assert [n for n, text in enumerate(lines) if "vouch" in text.lower()] == [2]
    assert lines[:2] == plain[:2]
    assert lines[3:-1] == plain[2:-1]
    assert not any("vouch" in text.lower() for text in plain)


def test_o9_b04_full_json_link_only_for_a_plain_https_url() -> None:
    report = sample_report(checks=[])
    url = "https://github.com/octo/calc/actions/runs/12/artifacts/34?check_suite_focus=true#x"
    head = [MARKER, f"**Patch Evidence: warn.** {escape(report['summary']['headline'])}", ""]
    assert render(report, url) == "\n".join([*head, f"{_footer(report)} [Full JSON]({url})"]) + "\n"
    assert render(report, json_url=url) == render(report, url)
    bare = "\n".join([*head, _footer(report)]) + "\n"
    assert render(report) == render(report, None) == bare
    rejected = [
        "",
        "http://example.com/evidence.json",
        "HTTPS://example.com/evidence.json",
        "https://",
        "javascript:alert(1)",
        " https://example.com/evidence.json",
        "https://example.com/a b",
        "https://example.com/a)[x](https://evil.example",
        "https://example.com/<script>",
        "https://example.com/a\nb",
        "https://example.com/evidence.json\n",
        'https://example.com/"onmouseover="x',
        "https://example.com/a\\b",
    ]
    for bad in rejected:
        assert render(report, bad) == bare, bad
    full = render(sample_report(), url).splitlines()
    assert full[-1].endswith(f"`. [Full JSON]({url})")
    assert full[:-1] == render(sample_report()).splitlines()[:-1]


def test_o9_b04_report_with_every_check_skipped_is_bullets_only() -> None:
    reasons = {
        "diff.units": "no changed units",
        "tests.delta": "stage disabled",
        "tests.fail_to_pass": "no changed test files",
        "coverage.changed_lines": "tests stage did not run",
        "mutation.changed_lines": "budget",
        "differential.behaviour": "not available",
        "properties.proposed": "properties stage not in this version",
    }
    checks = [_one(check_id, "skipped", {"reason": reason}) for check_id, reason in reasons.items()]
    checks[1]["evidence"].update({"new_failures": ["t::a"], "flaky": ["t::b"]})
    checks[4]["evidence"].update(
        {"total": 4, "survived": 1, "survivors": [{"file": "a.py", "line": 1, "operator": "x"}]}
    )
    report = sample_report(
        checks=checks,
        summary={"status": "skipped", "headline": "Nothing to check"},
        vouch={"present": True, "author": "octocat", "status": "vouched"},
    )
    url = "https://example.com/evidence.json"
    assert render(report, url) == (
        f"{MARKER}\n"
        "**Patch Evidence: skipped.** Nothing to check\n"
        "Vouch: @octocat is vouched.\n"
        "- `diff.units` skipped: no changed units\n"
        "- `tests.delta` skipped: stage disabled\n"
        "- `tests.fail_to_pass` skipped: no changed test files\n"
        "- `coverage.changed_lines` skipped: tests stage did not run\n"
        "- `mutation.changed_lines` skipped: budget\n"
        "- `differential.behaviour` skipped: not available\n"
        "- `properties.proposed` skipped: properties stage not in this version\n"
        "\n"
        f"{_footer(report)} [Full JSON]({url})\n"
    )


def test_o9_b04_unknown_check_and_failed_stage_are_bullets_whatever_their_evidence() -> None:
    lists: dict[str, Any] = {
        "tests": [{"id": "t::a", "verdict": "valid"}],
        "valid": 1,
        "uncovered": [{"file": "a.py", "lines": [1, 2]}],
        "changed": 2,
        "survivors": [{"file": "a.py", "line": 1, "operator": "x"}],
        "total": 1,
        "new_failures": ["t::a"],
    }
    report = sample_report(
        checks=[
            _one("lint.style", "warn", {**lists, "reason": "later version"}),
            _one("later.check", "pass", dict(lists)),
            _one("tests.fail_to_pass", "error", {**lists, "reason": "install failed"}),
            _one(
                "tests.fail_to_pass", "warn", {"tests": [], "reason": "no added or changed tests"}
            ),
        ]
    )
    assert render(report).splitlines()[2:] == [
        "- `lint.style` warn: later version",
        "- `later.check` pass",
        "- `tests.fail_to_pass` error: install failed",
        "- `tests.fail_to_pass` warn: no added or changed tests",
        "",
        _footer(report),
    ]


def test_o9_b04_differential_shows_three_examples_for_each_changed_unit() -> None:
    def example(n: int) -> dict[str, str]:
        return {"input": f"x={n}", "base": f"{n}", "head": f"raises builtins.ValueError {n}"}

    units = [
        {"name": "calc.same", "outcome": "same", "diverged": False, "examples": []},
        {
            "name": "calc.div",
            "outcome": "diverged",
            "diverged": True,
            "examples": [example(n) for n in range(5)],
        },
        {
            "name": "calc.skip",
            "outcome": "skipped",
            "diverged": False,
            "examples": [example(7)],
            "reason": "untyped",
        },
        {"name": "calc.Acc.add", "outcome": "diverged", "diverged": True, "examples": [example(9)]},
        {"name": "calc.bare", "outcome": "diverged", "diverged": True, "examples": []},
    ]
    evidence = {"compared": 4, "diverged": 3, "skipped": 1, "units": units}
    report = sample_report(checks=[_one("differential.behaviour", "warn", evidence)])
    opening = (
        "<details><summary><code>differential.behaviour</code> warn: "
        "3 of 4 compared units show a behaviour change</summary>"
    )
    assert render(report).splitlines()[2:] == [
        opening,
        "",
        "| Unit | Input | Base | Head |",
        "|---|---|---|---|",
        "| calc.div | x=0 | 0 | raises builtins.ValueError 0 |",
        "| calc.div | x=1 | 1 | raises builtins.ValueError 1 |",
        "| calc.div | x=2 | 2 | raises builtins.ValueError 2 |",
        "| calc.Acc.add | x=9 | 9 | raises builtins.ValueError 9 |",
        "",
        "</details>",
        "",
        _footer(report),
    ]


def test_o9_b04_tests_delta_lists_new_failures_then_flaky_tests() -> None:
    evidence = {
        "new_failures": ["tests.test_calc::test_add", "tests.test_calc::test_sub[1-2]"],
        "fixed": ["tests.test_calc::test_fixed"],
        "flaky": ["tests.test_net::test_slow"],
        "added": 1,
        "removed": 0,
        "fail_on": ["new_test_failures"],
    }
    report = sample_report(
        checks=[_one("tests.delta", "fail", evidence), sample_checks()[6]],
        summary={"status": "fail", "headline": "New test failures: 2"},
    )
    assert render(report).splitlines() == [
        MARKER,
        "**Patch Evidence: fail.** New test failures: 2",
        "<details><summary><code>tests.delta</code> fail: 2 newly failing, 1 flaky</summary>",
        "",
        "| Test | Kind |",
        "|---|---|",
        "| tests.test\\_calc::test\\_add | new failure |",
        "| tests.test\\_calc::test\\_sub\\[1-2\\] | new failure |",
        "| tests.test\\_net::test\\_slow | flaky |",
        "",
        "</details>",
        "",
        "- `properties.proposed` skipped: stage disabled",
        "",
        _footer(report),
    ]


@pytest.mark.parametrize(
    ("check_id", "evidence", "line"),
    [
        (
            "tests.delta",
            {"new_failures": [], "fixed": ["t::a"], "flaky": [], "added": 2, "removed": 0},
            "- `tests.delta` pass: 0 newly failing, 0 flaky",
        ),
        (
            "coverage.changed_lines",
            {"percent": 100.0, "changed": 8, "covered": 8, "uncovered": []},
            "- `coverage.changed_lines` pass: 8 of 8 changed lines covered",
        ),
        (
            "mutation.changed_lines",
            {
                "candidates": 9,
                "total": 5,
                "killed": 5,
                "survived": 0,
                "survivors": [],
                "score": 100,
            },
            "- `mutation.changed_lines` pass: 0 of 5 mutants survived",
        ),
        (
            "mutation.changed_lines",
            {"total": 5, "killed": 4, "survived": 1, "truncated": True, "reason": "budget"},
            "- `mutation.changed_lines` pass: 1 of 5 mutants survived",
        ),
        (
            "differential.behaviour",
            {
                "compared": 2,
                "diverged": 0,
                "skipped": 0,
                "units": [
                    {"name": "calc.add", "outcome": "same", "diverged": False, "examples": []}
                ],
            },
            "- `differential.behaviour` pass: 0 of 2 compared units show a behaviour change",
        ),
    ],
)
def test_o9_b04_check_with_numbers_and_no_rows_is_a_bullet_with_its_numbers(
    check_id: str, evidence: dict[str, Any], line: str
) -> None:
    report = sample_report(checks=[_one(check_id, "pass", evidence)])
    assert render(report).splitlines()[2:] == [line, "", _footer(report)]
