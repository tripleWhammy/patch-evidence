"""Bead B03, the report model and its schema check."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from patch_evidence.report import model, schema
from patch_evidence.report.digest import report_digest
from patch_evidence.report.model import CheckResult
from tests.o9_support import BASE_SHA, HEAD_SHA, SCHEMA_ID, sample_checks, sample_report

ROOT = Path(__file__).resolve().parents[1]
STATUSES = ("pass", "warn", "fail", "skipped", "error")
KEYS = [
    "schema",
    "repo",
    "pr",
    "base_sha",
    "head_sha",
    "tool",
    "seed",
    "sandbox",
    "budget",
    "summary",
    "checks",
    "vouch",
]


def _results(checks: list[dict[str, Any]] | None = None) -> list[CheckResult]:
    return [
        CheckResult(
            id=c["id"], status=c["status"], evidence=c["evidence"], duration_ms=c["duration_ms"]
        )
        for c in (sample_checks() if checks is None else checks)
    ]


def _build(**overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "repo": "octo/calc",
        "pr": 7,
        "base_sha": BASE_SHA,
        "head_sha": HEAD_SHA,
        "seed": 1337,
        "sandbox": "none",
        "total_minutes": 10,
        "used_seconds": 88,
        "checks": _results(),
        "vouch": {"present": False},
        "tool_version": "0.1.0",
    }
    args.update(overrides)
    return model.build_report(**args)


def _size(report: dict[str, Any]) -> int:
    return len(model.dumps(report).encode("utf-8"))


def _check(report: dict[str, Any], check_id: str) -> dict[str, Any]:
    (found,) = [c for c in report["checks"] if c["id"] == check_id]
    return found


def _big_checks(mutants: int) -> list[dict[str, Any]]:
    checks = sample_checks()
    _check({"checks": checks}, "mutation.changed_lines")["evidence"]["mutants"] = [
        {
            "file": "src/" + "d" * 300 + f"/module_{n % 97}.py",
            "line": n + 1,
            "column": 4,
            "operator": "cmp:<→<=",
            "result": "killed",
        }
        for n in range(mutants)
    ]
    return checks


def _factory_reader(path: Path) -> dict[str, Any] | str:
    """Stand-in for the OSS Factory's evidence reader (spec §3, "What the OSS Factory's G3 does
    with it"): the report as a dict, or a string saying why it is invalid evidence."""
    raw = path.read_bytes()
    if len(raw) > 1_000_000:
        return "invalid: too large"
    try:
        loaded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "invalid: not UTF-8 JSON"
    if not isinstance(loaded, dict):
        return "invalid: not an object"
    data: dict[str, Any] = loaded
    if data.get("schema") != "https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1":
        return "invalid: schema literal"
    if not isinstance(data.get("head_sha"), str):
        return "invalid: head_sha"
    pr = data.get("pr")
    if pr is not None and (not isinstance(pr, int) or isinstance(pr, bool)):
        return "invalid: pr"
    summary = data.get("summary")
    if not isinstance(summary, dict) or summary.get("status") not in STATUSES:
        return "invalid: summary.status"
    checks = data.get("checks")
    if not isinstance(checks, list):
        return "invalid: checks"
    for check in checks:
        if not isinstance(check, dict):
            return "invalid: check"
        if not isinstance(check.get("id"), str) or check.get("status") not in STATUSES:
            return "invalid: check id or status"
    return data


def test_o9_ac19_every_written_report_loads_in_the_factory_reader(tmp_path: Path) -> None:
    fail_checks = sample_checks()
    fail_checks[2]["status"] = "fail"
    fail_checks[2]["evidence"]["fail_on"] = ["pre_pass_tests"]
    skipped = [
        {"id": i, "status": "skipped", "duration_ms": 0, "evidence": {"reason": "stage disabled"}}
        for i in model.CHECK_IDS
    ]
    reports = {
        "typical": _build(),
        "local": _build(pr=None, sandbox="container", vouch={"present": True, "status": "unknown"}),
        "fail": _build(checks=_results(fail_checks)),
        "skipped": _build(checks=_results(skipped)),
        "empty": _build(checks=[]),
        "oversized": _build(checks=_results(_big_checks(3_000))),
    }
    for name, report in reports.items():
        path = tmp_path / f"{name}.json"
        path.write_text(model.dumps(report), encoding="utf-8")
        loaded = _factory_reader(path)
        assert isinstance(loaded, dict), f"{name}: {loaded}"
        assert loaded == report, name
        assert loaded["head_sha"] == HEAD_SHA, name
        assert schema.errors(loaded) == [], name
    assert reports["fail"]["summary"]["status"] == "fail"
    assert reports["local"]["pr"] is None
    assert reports["oversized"]["truncated"] is True
    assert (tmp_path / "oversized.json").stat().st_size <= model.MAX_REPORT_BYTES


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [
        ("", 5, ""),
        ("abc", 3, "abc"),
        ("abcd", 3, "ab…"),
        ("abcdef", 1, "…"),
        ("→→→→", 3, "→→…"),
        ("line one\nline two", 9, "line one…"),
    ],
)
def test_o9_b03_clip_cuts_to_the_limit_with_an_ellipsis(
    text: str, limit: int, expected: str
) -> None:
    assert model.clip(text, limit) == expected


def test_o9_b03_clip_defaults_to_max_text_and_rejects_a_limit_below_one() -> None:
    assert model.clip("x" * model.MAX_TEXT) == "x" * model.MAX_TEXT
    clipped = model.clip("x" * (model.MAX_TEXT + 1))
    assert len(clipped) == model.MAX_TEXT == 500
    assert clipped.endswith("x…")
    with pytest.raises(ValueError):
        model.clip("abc", 0)


def test_o9_b03_check_record_has_four_keys_and_its_own_evidence_dict() -> None:
    evidence: dict[str, object] = {"files": 1, "units": []}
    result = CheckResult(id="diff.units", status="pass", evidence=evidence, duration_ms=12)
    record = model.check_record(result)
    assert record == {"id": "diff.units", "status": "pass", "duration_ms": 12, "evidence": evidence}
    assert list(record) == ["id", "status", "duration_ms", "evidence"]
    assert record["evidence"] is not evidence
    assert model.check_record(CheckResult(id="tests.delta", status="skipped")) == {
        "id": "tests.delta",
        "status": "skipped",
        "duration_ms": 0,
        "evidence": {},
    }


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([], "skipped"),
        (["skipped", "skipped"], "skipped"),
        (["skipped", "pass"], "pass"),
        (["pass", "warn", "pass"], "warn"),
        (["warn", "error", "skipped"], "error"),
        (["error", "fail", "warn"], "fail"),
        (["pass", "skipped", "warn", "error", "fail"], "fail"),
    ],
)
def test_o9_b03_worst_status_follows_status_order(statuses: list[str], expected: str) -> None:
    assert model.worst_status(statuses) == expected
    assert model.worst_status(iter(statuses)) == expected


def test_o9_b03_worst_status_rejects_an_unknown_status() -> None:
    with pytest.raises(ValueError, match="passed"):
        model.worst_status(["pass", "passed"])


def test_o9_b03_headline_of_the_sample_checks_is_the_sample_headline() -> None:
    assert model.headline(sample_checks()) == sample_report()["summary"]["headline"]
    assert model.headline(list(reversed(sample_checks()))) == model.headline(sample_checks())


def _one(check_id: str, status: str, evidence: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"id": check_id, "status": status, "duration_ms": 1, "evidence": evidence}]


@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        ([], "Nothing to check"),
        (_one("diff.units", "pass", {"files": 2, "units": []}), "Nothing to check"),
        (
            _one("tests.delta", "fail", {"new_failures": ["a::b", "a::c"], "flaky": ["a::d"]}),
            "New test failures: 2",
        ),
        (_one("tests.delta", "warn", {"new_failures": [], "flaky": ["a::d"]}), "Nothing to check"),
        (
            _one(
                "tests.fail_to_pass",
                "pass",
                {"tests": [{"id": "t::a", "verdict": "valid"}], "valid": 3, "pre_pass": 1},
            ),
            "3/4 new tests fail on base and pass on head",
        ),
        (
            _one(
                "tests.fail_to_pass", "warn", {"tests": [], "reason": "no added or changed tests"}
            ),
            "Nothing to check",
        ),
        (
            _one("coverage.changed_lines", "pass", {"percent": 100.0, "changed": 4, "covered": 4}),
            "Tests cover 100% of changed lines",
        ),
        (
            _one("coverage.changed_lines", "warn", {"percent": 33.3, "changed": 3, "covered": 1}),
            "Tests cover 33.3% of changed lines",
        ),
        (
            _one("coverage.changed_lines", "skipped", {"reason": "no changed executable lines"}),
            "Nothing to check",
        ),
        (
            _one("mutation.changed_lines", "pass", {"total": 5, "survived": 0, "killed": 5}),
            "0/5 mutants survived",
        ),
        (
            _one("mutation.changed_lines", "error", {"total": 5, "survived": 2, "reason": "x"}),
            "Nothing to check",
        ),
        (
            _one("differential.behaviour", "pass", {"compared": 2, "diverged": 0, "units": []}),
            "Behaviour changes: 0",
        ),
        (
            _one("differential.behaviour", "skipped", {"compared": 0, "diverged": 0, "units": []}),
            "Nothing to check",
        ),
        (
            _one("differential.behaviour", "warn", {"compared": 2, "diverged": 1})
            + _one("tests.delta", "warn", {"new_failures": ["a::b"]})
            + _one("lint.style", "warn", {"total": 9}),
            "New test failures: 1; behaviour changes: 1",
        ),
    ],
)
def test_o9_b03_headline_is_built_from_check_numbers(
    checks: list[dict[str, Any]], expected: str
) -> None:
    assert model.headline(checks) == expected


def test_o9_b03_build_report_has_the_keys_in_order_and_a_matching_digest() -> None:
    report = _build()
    assert list(report) == [*KEYS, "report_digest"]
    assert report["schema"] == SCHEMA_ID == model.SCHEMA_ID
    assert report["tool"] == {
        "name": "patch-evidence",
        "version": "0.1.0",
        "adapters": {"python": "0.1"},
    }
    assert report["budget"] == {"total_minutes": 10, "used_seconds": 88}
    assert report["summary"] == {
        "status": "warn",
        "headline": model.headline(sample_checks()),
    }
    assert report["checks"] == sample_checks()
    assert report["report_digest"] == report_digest(report)
    assert report == sample_report()
    assert schema.errors(report) == []
    reordered = _build(checks=list(reversed(_results())), used_seconds=3)
    assert [c["id"] for c in reordered["checks"]] == list(reversed(model.CHECK_IDS))
    assert reordered["report_digest"] != report["report_digest"]
    assert _build(used_seconds=3)["report_digest"] == report["report_digest"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"head_sha": "b" * 39},
        {"base_sha": "main"},
        {"repo": "not a slug"},
        {"pr": 0},
        {"sandbox": "docker"},
        {"tool_version": ""},
        {"used_seconds": -1},
        {"total_minutes": 0},
        {"vouch": {"author": "octocat"}},
        {"checks": [CheckResult(id="tests.delta", status="fail", evidence={"new_failures": []})]},
        {"checks": [CheckResult(id="diff.units", status="pass", evidence={"reason": "x" * 501})]},
        {"checks": [CheckResult(id="Not An Id", status="pass")]},
    ],
)
def test_o9_b03_build_report_never_returns_an_invalid_report(overrides: dict[str, Any]) -> None:
    with pytest.raises(schema.SchemaError) as caught:
        _build(**overrides)
    assert caught.value.errors
    assert all(isinstance(line, str) and ": " in line for line in caught.value.errors)


def test_o9_b03_build_report_cuts_an_oversized_report_and_says_so() -> None:
    report = _build(checks=_results(_big_checks(3_000)))
    assert _size(report) <= model.MAX_REPORT_BYTES
    assert list(report) == [*KEYS, "truncated", "report_digest"]
    assert report["truncated"] is True
    mutation = _check(report, "mutation.changed_lines")["evidence"]
    assert mutation["truncated"] is True
    assert 0 < len(mutation["mutants"]) < 3_000
    assert mutation["total"] == 18
    assert "truncated" not in _check(report, "tests.fail_to_pass")["evidence"]
    assert len(_check(report, "tests.fail_to_pass")["evidence"]["tests"]) == 2
    assert report["report_digest"] == report_digest(report)
    assert schema.errors(report) == []
    assert _build(checks=_results(_big_checks(3_000))) == report


def test_o9_b03_truncate_leaves_a_report_under_the_limit_alone() -> None:
    report = sample_report()
    before = copy.deepcopy(report)
    assert model.truncate(report) is report
    assert report == before
    assert model.truncate(report, _size(report)) is report
    assert report == before
    assert "truncated" not in report


def test_o9_b03_truncate_halves_the_longest_list_first() -> None:
    report = sample_report()
    delta = _check(report, "tests.delta")["evidence"]
    fail_to_pass = _check(report, "tests.fail_to_pass")["evidence"]
    delta["fixed"] = [f"tests.test_calc::test_fixed_{n}" for n in range(64)]
    fail_to_pass["files"] = [f"tests/test_{n}.py" for n in range(10)]
    limit = _size(report) - 1
    assert model.truncate(report, limit) is report
    assert delta["fixed"] == [f"tests.test_calc::test_fixed_{n}" for n in range(32)]
    assert delta["truncated"] is True
    assert len(fail_to_pass["files"]) == 10
    assert "truncated" not in fail_to_pass
    assert report["truncated"] is True
    assert report["report_digest"] == report_digest(report)
    assert _size(report) <= limit


def test_o9_b03_truncate_breaks_ties_by_check_order_then_key_name() -> None:
    report = sample_report()
    delta = _check(report, "tests.delta")["evidence"]
    coverage = _check(report, "coverage.changed_lines")["evidence"]
    delta["new_failures"] = [f"t::new_{n}" for n in range(8)]
    delta["fixed"] = [f"t::fixed_{n}" for n in range(8)]
    coverage["uncovered"] = [{"file": "src/calc.py", "lines": [n, n]} for n in range(1, 9)]
    model.truncate(report, _size(report) - 1)
    assert (len(delta["fixed"]), len(delta["new_failures"]), len(coverage["uncovered"])) == (
        4,
        8,
        8,
    )
    assert "truncated" not in coverage
    model.truncate(report, _size(report) - 1)
    assert (len(delta["fixed"]), len(delta["new_failures"]), len(coverage["uncovered"])) == (
        4,
        4,
        8,
    )
    model.truncate(report, _size(report) - 1)
    assert (len(delta["fixed"]), len(delta["new_failures"]), len(coverage["uncovered"])) == (
        4,
        4,
        4,
    )
    assert coverage["truncated"] is True


def test_o9_b03_truncate_repeats_until_the_report_fits_and_cuts_no_more() -> None:
    report = sample_report()
    del report["report_digest"]
    mutation = _check(report, "mutation.changed_lines")["evidence"]
    original = [
        {
            "file": "src/calc.py",
            "line": n + 1,
            "column": 0,
            "operator": "x" * 80,
            "result": "killed",
        }
        for n in range(64)
    ]
    mutation["mutants"] = list(original)
    probe = copy.deepcopy(report)
    _check(probe, "mutation.changed_lines")["evidence"]["mutants"] = original[:20]
    limit = _size(probe)
    model.truncate(report, limit)
    assert mutation["mutants"] == original[:16]
    assert _size(report) <= limit
    assert "report_digest" not in report
    assert report["truncated"] is True


def test_o9_b03_truncate_never_cuts_fail_on_and_gives_up_with_value_error() -> None:
    report = sample_report()
    check = _check(report, "tests.fail_to_pass")
    check["status"] = "fail"
    rules = ["pre_pass_tests", "new_test_failures", "mutation_score_below"]
    check["evidence"]["fail_on"] = list(rules)
    model.truncate(report, _size(report) - 1)
    assert check["evidence"]["fail_on"] == rules
    assert check["evidence"]["tests"] == [{"id": "tests.test_calc::test_add", "verdict": "valid"}]
    assert check["evidence"]["truncated"] is True
    with pytest.raises(ValueError):
        model.truncate(report, 200)
    assert check["evidence"]["fail_on"] == rules
    assert schema.errors({**report, "report_digest": report_digest(report)}) == []


def test_o9_b03_dumps_is_indented_utf8_text_with_one_final_newline() -> None:
    assert model.dumps({"b": "→", "a": [1]}) == '{\n  "b": "→",\n  "a": [\n    1\n  ]\n}\n'
    report = sample_report()
    assert json.loads(model.dumps(report)) == report
    assert "cmp:<→<=" in model.dumps(report)


def test_o9_b03_load_schema_is_the_normative_file_and_a_fresh_copy() -> None:
    loaded = schema.load_schema()
    on_disk = json.loads((ROOT / "schema" / "evidence-v1.json").read_text(encoding="utf-8"))
    assert loaded == on_disk
    assert loaded["$id"] == SCHEMA_ID
    loaded.clear()
    assert schema.load_schema() == on_disk


def test_o9_b03_the_sample_report_and_forward_compatible_reports_are_valid() -> None:
    assert schema.errors(sample_report()) == []
    schema.validate(sample_report())
    later = sample_report(later_key={"anything": [1, 2]}, pr=None, sandbox="container")
    later["checks"].append(
        {"id": "lint.style", "status": "warn", "evidence": {"problems": 3, "new_key": "x"}}
    )
    later["checks"][0]["evidence"]["later"] = True
    assert schema.errors(later) == []
    schema.validate(later)
    assert schema.errors(sample_report(checks=[])) == []


def _set(path: tuple[str | int, ...], value: Any) -> dict[str, Any]:
    report = sample_report()
    target: Any = report
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    return report


def _drop(path: tuple[str | int, ...]) -> dict[str, Any]:
    report = sample_report()
    target: Any = report
    for part in path[:-1]:
        target = target[part]
    del target[path[-1]]
    return report


@pytest.mark.parametrize(
    ("report", "where", "word"),
    [
        (
            _set(("schema",), "https://github.com/tripleWhammy/patch-evidence/schema/evidence/v2"),
            "$.schema: ",
            "",
        ),
        (_set(("head_sha",), "b" * 39), "$.head_sha: ", ""),
        (_set(("base_sha",), "A" * 40), "$.base_sha: ", ""),
        (_set(("head_sha",), "b" * 40 + "\n"), "$.head_sha: ", ""),
        (_set(("checks", 1, "id"), "tests.delta\n"), "$.checks[1].id: ", ""),
        (_set(("report_digest",), "sha256:" + "g" * 64), "$.report_digest: ", ""),
        (_set(("report_digest",), "md5:" + "0" * 32), "$.report_digest: ", ""),
        (_set(("pr",), "7"), "$.pr: ", ""),
        (_set(("summary", "status"), "passed"), "$.summary.status: ", ""),
        (_set(("summary", "headline"), "x" * 301), "$.summary.headline: ", ""),
        (_set(("checks", 2, "status"), "fail"), "$.checks[2].evidence: ", "fail_on"),
        (_set(("checks", 0, "status"), "unknown"), "$.checks[0].status: ", ""),
        (
            _set(("checks", 2, "evidence", "tests", 1, "verdict"), "maybe"),
            "$.checks[2].evidence.tests[1].verdict: ",
            "",
        ),
        (
            _set(("checks", 3, "evidence", "uncovered", 0, "lines"), [40]),
            "$.checks[3].evidence.uncovered[0].lines: ",
            "",
        ),
        (_set(("checks", 6, "evidence", "reason"), "x" * 501), "$.checks[6].evidence.reason: ", ""),
        (_set(("vouch",), {"status": "vouched"}), "$.vouch: ", "present"),
        (_drop(("repo",)), "$: ", "repo"),
        (_drop(("report_digest",)), "$: ", "report_digest"),
        (_drop(("checks", 4, "evidence")), "$.checks[4]: ", "evidence"),
        (_drop(("budget", "used_seconds")), "$.budget: ", "used_seconds"),
    ],
)
def test_o9_b03_schema_errors_name_the_place_of_each_problem(
    report: dict[str, Any], where: str, word: str
) -> None:
    found = schema.errors(report)
    assert [line for line in found if line.startswith(where) and word in line], found
    with pytest.raises(schema.SchemaError) as caught:
        schema.validate(report)
    assert caught.value.errors == found
    assert where.rstrip() in str(caught.value)


@pytest.mark.parametrize("value", [None, [], [sample_report()], "{}", 7, 1.5, True, b"{}"])
def test_o9_b03_schema_errors_gives_one_line_for_a_non_object(value: object) -> None:
    found = schema.errors(value)
    assert len(found) == 1
    assert found[0].startswith("$: ")


def test_o9_b03_schema_errors_are_sorted_bounded_and_single_line() -> None:
    report = sample_report(repo="<img src=x>\n" * 40, head_sha="<" * 5_000)
    report["summary"]["status"] = "passed"
    report["checks"][2]["evidence"]["tests"] = [
        {"id": f"t::{n}", "verdict": "maybe\nnot"} for n in range(150)
    ]
    found = schema.errors(report)
    assert found == sorted(found)
    assert len(set(found)) == len(found)
    assert 4 <= len(found) <= 100
    assert all(len(line) <= model.MAX_TEXT and "\n" not in line for line in found)
    assert schema.errors(report) == found
