"""Bead B25, the command line."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from patch_evidence import cli, pipeline
from patch_evidence.report import schema
from patch_evidence.report.model import CHECK_IDS
from patch_evidence.report.render_md import MARKER, MAX_LINES
from tests.o9_support import make_repo, sample_report

BUGGY = "def add(a, b):\n    return a - b\n\n\ndef twice(a):\n    return a * 2\n"
FIXED = BUGGY.replace("a - b", "a + b")
TRIPLED = FIXED.replace("a * 2", "a * 3")
TEST_ADD = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
TEST_TWICE = "from calc import twice\n\n\ndef test_twice():\n    assert twice(2) == 4\n"
STEADY = "def test_sometimes():\n    assert True\n"
FLAKY = (
    "from pathlib import Path\n\n\n"
    "def test_sometimes():\n"
    '    marker = Path(__file__).with_name("ran_once")\n'
    "    if not marker.exists():\n"
    '        marker.write_text("x")\n'
    '        raise AssertionError("fails the first time it runs in a checkout")\n'
)
GRADES = (
    "def add(a, b):\n"
    "    return a + b\n"
    "\n\n"
    "def grade(score):\n"  # line 5
    "    if score >= 90:\n"
    '        return "A"\n'
    "    if score >= 80:\n"
    '        return "B"\n'
    "    if score >= 70:\n"  # line 10
    '        return "C"\n'
    '    return "F"\n'
    "\n\n"
    "def shout(text):\n"  # line 15
    "    return text.upper()\n"
)
TEST_GRADES = (
    "from calc import grade\n\n\n"
    'def test_a():\n    assert grade(95) == "A"\n\n\n'
    'def test_b():\n    assert grade(85) == "B"\n'
)
VOUCHED = "# people we trust\noctocat\n-github:mallory sent spam\n"


def _run(repo: Path, out: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    """Run the CLI on branch `pr` against `main`; the report is {} when none was written."""
    argv = ["run", "--path", str(repo), "--base", "main", "--head", "pr", "--out", str(out)]
    code = cli.main([*argv, "--sandbox", "none", *extra])
    written = out / "evidence.json"
    report = json.loads(written.read_text(encoding="utf-8")) if written.is_file() else {}
    return code, report


def _check(report: dict[str, Any], check_id: str) -> dict[str, Any]:
    (found,) = [c for c in report["checks"] if c["id"] == check_id]
    return found


def _without_timings(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _without_timings(v)
            for k, v in value.items()
            if k not in ("duration_ms", "used_seconds")
        }
    if isinstance(value, list):
        return [_without_timings(v) for v in value]
    return value


def test_o9_ac01_a_new_test_that_fails_on_base_is_valid_and_the_report_matches_the_schema(
    tmp_path: Path,
) -> None:
    repo = make_repo(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, "tests/test_calc.py": TEST_ADD}
    )
    code, report = _run(repo, tmp_path / "out", "--seed", "1", "--stages", "diff,tests")
    assert code == 0
    schema.validate(report)
    check = _check(report, "tests.fail_to_pass")
    assert check["status"] == "pass"
    assert check["evidence"]["tests"] == [{"id": "tests.test_calc::test_add", "verdict": "valid"}]
    assert (tmp_path / "out" / "evidence.md").read_text(encoding="utf-8").startswith(MARKER)


def test_o9_ac02_a_new_test_that_already_passes_on_base_is_pre_pass_and_only_warns(
    tmp_path: Path,
) -> None:
    repo = make_repo(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, "tests/test_calc.py": TEST_TWICE}
    )
    code, report = _run(repo, tmp_path / "out", "--stages", "diff,tests")
    assert code == 0
    check = _check(report, "tests.fail_to_pass")
    assert check["status"] == "warn"
    assert check["evidence"]["tests"] == [
        {"id": "tests.test_calc::test_twice", "verdict": "pre_pass"}
    ]
    assert "fail_on" not in check["evidence"]


def test_o9_ac03_the_base_config_rule_pre_pass_tests_fails_the_run(tmp_path: Path) -> None:
    rules = "version: 1\nfail_on:\n  pre_pass_tests: true\n"
    repo = make_repo(
        tmp_path,
        {"calc.py": BUGGY, ".patch-evidence.yml": rules},
        {"calc.py": FIXED, "tests/test_calc.py": TEST_TWICE},
    )
    code, report = _run(repo, tmp_path / "out", "--stages", "diff,tests")
    assert code == 1
    check = _check(report, "tests.fail_to_pass")
    assert check["status"] == "fail"
    assert check["evidence"]["fail_on"] == ["pre_pass_tests"]
    assert report["summary"]["status"] == "fail"


def test_o9_ac04_a_test_that_passes_on_base_and_fails_on_head_fails_the_run_under_the_rule(
    tmp_path: Path,
) -> None:
    rules = "fail_on:\n  new_test_failures: true\n"
    repo = make_repo(
        tmp_path,
        {"calc.py": FIXED, "tests/test_calc.py": TEST_TWICE, ".patch-evidence.yml": rules},
        {"calc.py": TRIPLED},
    )
    code, report = _run(repo, tmp_path / "out", "--stages", "diff,tests")
    assert code == 1
    check = _check(report, "tests.delta")
    assert check["status"] == "fail"
    assert check["evidence"]["new_failures"] == ["tests.test_calc::test_twice"]
    assert check["evidence"]["fail_on"] == ["new_test_failures"]


def test_o9_ac05_a_test_that_passes_on_one_retry_is_flaky_and_never_fails_the_run(
    tmp_path: Path,
) -> None:
    rules = "fail_on:\n  new_test_failures: true\n"
    repo = make_repo(
        tmp_path,
        {"calc.py": FIXED, "tests/test_flaky.py": STEADY, ".patch-evidence.yml": rules},
        {"tests/test_flaky.py": FLAKY},
    )
    code, report = _run(repo, tmp_path / "out", "--stages", "diff,tests")
    check = _check(report, "tests.delta")
    assert check["evidence"]["flaky"] == ["tests.test_flaky::test_sometimes"]
    assert check["evidence"]["new_failures"] == []
    assert check["status"] == "warn"
    assert code == 0


def test_o9_ac06_six_of_ten_changed_lines_covered_is_sixty_percent_with_ranges(
    tmp_path: Path,
) -> None:
    repo = make_repo(
        tmp_path,
        {"calc.py": "def add(a, b):\n    return a + b\n"},
        {"calc.py": GRADES, "tests/test_calc.py": TEST_GRADES},
    )
    code, report = _run(repo, tmp_path / "out", "--stages", "diff,tests,coverage")
    assert code == 0
    evidence = _check(report, "coverage.changed_lines")["evidence"]
    assert evidence["percent"] == 60.0
    assert (evidence["changed"], evidence["covered"]) == (10, 6)
    assert evidence["uncovered"] == [
        {"file": "calc.py", "lines": [10, 12]},
        {"file": "calc.py", "lines": [16, 16]},
    ]


def test_o9_ac11_two_runs_with_one_seed_differ_only_in_timings(tmp_path: Path) -> None:
    repo = make_repo(
        tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED, "tests/test_calc.py": TEST_ADD}
    )
    stages = ("--seed", "1337", "--stages", "diff,tests,coverage")
    first_code, first = _run(repo, tmp_path / "one", *stages)
    second_code, second = _run(repo, tmp_path / "two", *stages)
    assert (first_code, second_code) == (0, 0)
    assert first["seed"] == 1337
    assert _without_timings(first) == _without_timings(second)
    assert first["report_digest"] == second["report_digest"]


def test_o9_ac17_the_comment_has_one_vouch_line_and_no_check_status_changes(
    tmp_path: Path,
) -> None:
    repo = make_repo(
        tmp_path, {"calc.py": BUGGY, ".github/VOUCHED.td": VOUCHED}, {"calc.py": FIXED}
    )
    common = ("--pr", "5", "--stages", "diff")
    code, vouched = _run(repo, tmp_path / "one", *common, "--author", "octocat")
    assert code == 0
    assert vouched["vouch"] == {"present": True, "author": "octocat", "status": "vouched"}
    comment = (tmp_path / "one" / "evidence.md").read_text(encoding="utf-8")
    lines = [line for line in comment.splitlines() if "vouch" in line.lower()]
    assert len(lines) == 1
    assert "octocat" in lines[0] and "vouched" in lines[0]

    _, denounced = _run(repo, tmp_path / "two", *common, "--author", "mallory")
    assert denounced["vouch"]["status"] == "denounced"
    assert [c["status"] for c in denounced["checks"]] == [c["status"] for c in vouched["checks"]]
    assert denounced["summary"]["status"] == vouched["summary"]["status"]


def test_o9_b25_stages_flag_limits_what_runs(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    code, report = _run(repo, tmp_path / "out", "--stages", " diff ")
    assert code == 0
    assert [c["id"] for c in report["checks"]] == list(CHECK_IDS)
    units = _check(report, "diff.units")
    assert units["status"] == "pass"
    assert [u["name"] for u in units["evidence"]["units"]] == ["calc.add"]
    for check in report["checks"][1:]:
        assert check["status"] == "skipped"
        assert check["evidence"]["reason"] == "stage disabled"


def test_o9_b25_an_unknown_stage_is_exit_2_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    assert _run(repo, tmp_path / "good", "--stages", "diff")[0] == 0
    capsys.readouterr()
    code, report = _run(repo, tmp_path / "bad", "--stages", "diff,nope")
    assert code == 2
    assert report == {}
    assert not (tmp_path / "bad" / "evidence.md").exists()
    assert capsys.readouterr().err.startswith("patch-evidence: ")


def test_o9_b25_config_flag_reads_that_file_and_a_missing_one_is_exit_2(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    profile = tmp_path / "profile.yml"
    profile.write_text("stages: [diff]\nbudget:\n  total_minutes: 3\n", encoding="utf-8")
    code, report = _run(repo, tmp_path / "out", "--config", str(profile))
    assert code == 0
    assert report["budget"]["total_minutes"] == 3
    assert _check(report, "tests.delta")["evidence"]["reason"] == "stage disabled"
    assert _run(repo, tmp_path / "none", "--config", str(tmp_path / "missing.yml"))[0] == 2


def test_o9_b25_a_bad_config_on_base_is_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(
        tmp_path, {"calc.py": BUGGY, ".patch-evidence.yml": "version: 2\n"}, {"calc.py": FIXED}
    )
    code, report = _run(repo, tmp_path / "out")
    assert code == 2
    assert report == {}
    err = capsys.readouterr().err
    assert err.startswith("patch-evidence: ") and "version" in err


def test_o9_b25_render_prints_markdown_json_and_sarif(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = sample_report()
    source = tmp_path / "evidence.json"
    source.write_text(json.dumps(report), encoding="utf-8")
    assert cli.main(["render", "--in", str(source), "--format", "md"]) == 0
    markdown = capsys.readouterr().out
    assert markdown.startswith(MARKER) and markdown.endswith("\n")
    assert not markdown.endswith("\n\n")
    assert len(markdown.splitlines()) <= MAX_LINES
    assert cli.main(["render", "--in", str(source), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert cli.main(["render", "--in", str(source), "--format", "sarif"]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == "2.1.0"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["evidence.json"]


def test_o9_b25_render_rejects_missing_broken_invalid_and_oversized_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps(sample_report()), encoding="utf-8")
    assert cli.main(["render", "--in", str(good), "--format", "md"]) == 0
    cases = {
        "broken.json": "{not json",
        "invalid.json": json.dumps({"schema": "nope"}),
        "huge.json": json.dumps(sample_report()) + " " * 1_000_001,
    }
    for name, text in cases.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    for name in ("missing.json", *cases):
        capsys.readouterr()
        assert cli.main(["render", "--in", str(tmp_path / name), "--format", "md"]) == 2, name
        captured = capsys.readouterr()
        assert captured.err.startswith("patch-evidence: "), name
        assert captured.out == "", name


def test_o9_b25_explain_prints_a_check_and_rejects_an_unknown_id(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["explain", "tests.fail_to_pass"]) == 0
    out = capsys.readouterr().out
    assert "tests.fail_to_pass" in out and "pre_pass_tests" in out
    assert cli.main(["explain", "nope.nope"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("patch-evidence: ") and "diff.units" in err


def test_o9_b25_version_prints_the_tool_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("patch-evidence ")


def test_o9_b25_llm_flag_is_accepted_and_reported_as_not_in_this_version(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    code, report = _run(repo, tmp_path / "out", "--stages", "diff", "--llm")
    assert code == 0
    check = _check(report, "properties.proposed")
    assert check["status"] == "skipped"
    assert check["evidence"]["reason"] == "properties stage not in this version"


def test_o9_b25_outputs_are_whole_and_stdout_is_one_summary_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    out = tmp_path / "deep" / "out"
    code, report = _run(repo, out, "--stages", "diff")
    assert code == 0
    assert sorted(os.listdir(out)) == ["evidence.json", "evidence.md"]
    comment = (out / "evidence.md").read_text(encoding="utf-8")
    assert comment.startswith(MARKER) and len(comment.splitlines()) <= MAX_LINES
    summary = report["summary"]
    assert capsys.readouterr().out == f"{summary['status']}: {summary['headline']}\n"
    assert _run(repo, out, "--stages", "diff")[0] == 0
    assert sorted(os.listdir(out)) == ["evidence.json", "evidence.md"]


def test_o9_b25_the_author_comes_from_the_event_file_when_not_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY, "VOUCHED.td": VOUCHED}, {"calc.py": FIXED})
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"user": {"login": "octocat"}}}), "utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    code, report = _run(repo, tmp_path / "one", "--stages", "diff")
    assert code == 0
    assert report["vouch"] == {"present": True, "author": "octocat", "status": "vouched"}

    event.write_text("{not json", "utf-8")
    code, report = _run(repo, tmp_path / "two", "--stages", "diff")
    assert code == 0
    assert report["vouch"] == {"present": True, "status": "unknown"}

    code, report = _run(repo, tmp_path / "three", "--stages", "diff", "--author", "mallory")
    assert report["vouch"]["status"] == "denounced"


def test_o9_b25_fail_on_flag_takes_the_two_rules_and_bad_values_are_exit_2(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    accepted = ("--stages", "diff", "--fail-on", "new_test_failures", "--fail-on", "pre_pass_tests")
    assert _run(repo, tmp_path / "ok", *accepted)[0] == 0
    rejected: list[tuple[str, ...]] = [
        ("--fail-on", "mutation_score_below"),
        ("--pr", "0"),
        ("--timeout", "0"),
        ("--repo", "not a slug"),
        ("--sandbox", "vm"),
        ("--stages", ""),
    ]
    for index, extra in enumerate(rejected):
        code, report = _run(repo, tmp_path / f"bad{index}", "--stages", "diff", *extra)
        assert (code, report) == (2, {}), extra


def test_o9_b25_seed_repo_pr_and_sandbox_reach_the_report(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"calc.py": BUGGY}, {"calc.py": FIXED})
    extra = ("--stages", "diff", "--seed", "9", "--repo", "octo/calc", "--pr", "12")
    code, report = _run(repo, tmp_path / "out", *extra)
    assert code == 0
    assert (report["seed"], report["repo"], report["pr"]) == (9, "octo/calc", 12)
    assert report["sandbox"] == "none"
    schema.validate(report)


def test_o9_b25_the_legacy_pipeline_entry_points_are_gone() -> None:
    assert cli.main(["--version"]) == 0
    for name in ("run", "headline", "FAIL_ON_KEYS"):
        assert not hasattr(pipeline, name), name
