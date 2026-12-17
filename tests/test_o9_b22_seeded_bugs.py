"""Bead B22, the seeded-bug eval."""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from evals.seeded_bugs import harness

from tests.o9_support import SCHEMA_ID, sample_report

GOOD_MANIFEST = json.dumps({"unit": "calc.add", "description": "add subtracts"})
SURVIVOR_OPERATOR = "cmp:<→<="


def _fixture(
    root: Path, name: str, manifest: str | None = GOOD_MANIFEST, *, base: bool = True
) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    if manifest is not None:
        (folder / "manifest.json").write_text(manifest, encoding="utf-8")
    if base:
        (folder / "base").mkdir()
    (folder / "head").mkdir()


def _files(tree: Path) -> dict[str, str]:
    return {
        path.relative_to(tree).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(tree.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def _check(report: dict[str, Any], check_id: str) -> dict[str, Any]:
    return next(check for check in report["checks"] if check["id"] == check_id)


def _survivor_report(file: str, line: int, status: str = "warn") -> dict[str, Any]:
    """The sample report with nothing diverged and one mutation survivor at ``file:line``.

    Its `diff.units` evidence places `calc.add` in `src/calc.py`, lines 1 to 4.
    """
    report = sample_report()
    differential = _check(report, "differential.behaviour")
    differential["status"] = "pass"
    differential["evidence"].update({"diverged": 0, "units": []})
    mutation = _check(report, "mutation.changed_lines")
    mutation["status"] = status
    mutation["evidence"]["survivors"] = [
        {"file": file, "line": line, "operator": SURVIVOR_OPERATOR}
    ]
    return report


def test_o9_ac20_seeded_bug_eval_flags_at_least_sixty_percent(tmp_path: Path) -> None:
    cases = harness.load_cases()
    assert len(cases) == harness.CASES == 10
    before = _files(harness.FIXTURES)
    results: dict[str, bool] = {}
    for case in cases:
        report = harness.run_case(case, tmp_path / case.name)
        assert report["schema"] == SCHEMA_ID
        assert report["repo"] == f"seeded-bugs/{case.name}"
        assert report["sandbox"] == "none"
        assert report["base_sha"] != report["head_sha"]
        results[case.name] = harness.flagged(report, case.unit)
    assert _files(harness.FIXTURES) == before, "a run must not write into the fixtures"
    assert harness.TARGET_PERCENT == 60.0
    assert harness.score(results) >= harness.TARGET_PERCENT, results


def test_o9_b22_shipped_fixtures_are_well_formed() -> None:
    cases = harness.load_cases()
    assert len(cases) == harness.CASES
    assert [case.name for case in cases] == sorted({case.name for case in cases})
    base_modules: set[str] = set()
    with_tests = 0
    for case in cases:
        assert re.fullmatch(r"[a-z0-9_]+", case.name), case.name
        assert re.fullmatch(r"[a-z_][a-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){1,2}", case.unit)
        manifest = json.loads((case.base.parent / "manifest.json").read_text(encoding="utf-8"))
        assert isinstance(manifest["description"], str) and manifest["description"].strip()
        module = case.unit.split(".")[0]
        source, tests = f"{module}.py", f"test_{module}.py"
        base, head = _files(case.base), _files(case.head)
        assert set(base) == set(head), f"{case.name}: base and head hold different files"
        assert source in base, f"{case.name}: {source} is missing"
        assert set(base) <= {source, tests, ".patch-evidence.yml"}, f"{case.name}: extra files"
        for rel in base:
            if rel != source:
                assert base[rel] == head[rel], f"{case.name}: only {source} may differ"
        delta = list(
            difflib.unified_diff(base[source].splitlines(), head[source].splitlines(), n=0)
        )
        added = [line for line in delta if line.startswith("+") and not line.startswith("+++")]
        removed = [line for line in delta if line.startswith("-") and not line.startswith("---")]
        assert added or removed, f"{case.name}: head does not change {source}"
        assert len(added) <= 5 and len(removed) <= 5, f"{case.name}: the change is too large"
        assert f"def {case.unit.split('.')[-1]}(" in head[source], f"{case.name}: unit not found"
        base_modules.add(base[source])
        with_tests += tests in base
    assert len(base_modules) == harness.CASES, "two fixtures share a base module"
    assert 0 < with_tests < harness.CASES, "some fixtures have tests and some have none"


def test_o9_b22_load_cases_reads_fixtures_sorted_by_name(tmp_path: Path) -> None:
    _fixture(tmp_path, "zeta", json.dumps({"unit": "shapes.Rect.area", "description": "x"}))
    _fixture(tmp_path, "alpha")
    _fixture(tmp_path, "mid_2", json.dumps({"unit": "m.f", "description": "x", "extra": 1}))
    (tmp_path / "README.md").write_text("not a fixture\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / ".hidden").mkdir()

    cases = harness.load_cases(tmp_path)

    assert [case.name for case in cases] == ["alpha", "mid_2", "zeta"]
    assert cases[0] == harness.Case(
        name="alpha",
        base=tmp_path / "alpha" / "base",
        head=tmp_path / "alpha" / "head",
        unit="calc.add",
    )
    assert cases[2].unit == "shapes.Rect.area"


def test_o9_b22_load_cases_empty_root_and_missing_root(tmp_path: Path) -> None:
    assert harness.load_cases(tmp_path) == []
    with pytest.raises(ValueError, match="no_such_root"):
        harness.load_cases(tmp_path / "no_such_root")


@pytest.mark.parametrize(
    "manifest",
    [
        None,
        "{",
        "[]",
        json.dumps({"description": "no unit"}),
        json.dumps({"unit": "calc", "description": "no dot"}),
        json.dumps({"unit": "calc.add()", "description": "not identifiers"}),
        json.dumps({"unit": 7, "description": "not text"}),
        json.dumps({"unit": "calc.add"}),
        json.dumps({"unit": "calc.add", "description": ""}),
        json.dumps({"unit": "calc.add", "description": "x" * 70_000}),
    ],
    ids=[
        "missing",
        "not_json",
        "not_an_object",
        "no_unit",
        "undotted_unit",
        "unit_not_identifiers",
        "unit_not_text",
        "no_description",
        "empty_description",
        "oversized",
    ],
)
def test_o9_b22_load_cases_rejects_a_bad_manifest(tmp_path: Path, manifest: str | None) -> None:
    _fixture(tmp_path, "alpha")
    _fixture(tmp_path, "broken_one", manifest)
    with pytest.raises(ValueError, match="broken_one"):
        harness.load_cases(tmp_path)


def test_o9_b22_load_cases_rejects_a_fixture_without_base_or_head(tmp_path: Path) -> None:
    _fixture(tmp_path, "no_base_here", base=False)
    with pytest.raises(ValueError, match="no_base_here"):
        harness.load_cases(tmp_path)
    other = tmp_path / "second_root"
    _fixture(other, "no_head_here")
    (other / "no_head_here" / "head").rmdir()
    with pytest.raises(ValueError, match="no_head_here"):
        harness.load_cases(other)
    third = tmp_path / "third_root"
    _fixture(third, "Bad-Name")
    with pytest.raises(ValueError, match="Bad-Name"):
        harness.load_cases(third)


@pytest.mark.parametrize(
    ("unit", "expected"),
    [("calc.add", True), ("calc.twice", False), ("calc.absent", False), ("add", False)],
)
def test_o9_b22_flagged_by_a_diverged_unit(unit: str, expected: bool) -> None:
    # The sample report lists calc.add as diverged and calc.twice as skipped; its one mutation
    # survivor (line 42) lies outside every listed unit.
    assert harness.flagged(sample_report(), unit) is expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [("warn", True), ("fail", True), ("pass", False), ("skipped", False), ("error", False)],
)
def test_o9_b22_flagged_needs_a_warn_or_fail_differential_check(
    status: str, expected: bool
) -> None:
    report = sample_report()
    _check(report, "differential.behaviour")["status"] = status
    assert harness.flagged(report, "calc.add") is expected


@pytest.mark.parametrize(
    ("file", "line", "expected"),
    [
        ("src/calc.py", 1, True),
        ("src/calc.py", 3, True),
        ("src/calc.py", 4, True),
        ("src/calc.py", 5, False),
        ("src/calc.py", 0, False),
        ("src/other.py", 2, False),
    ],
)
def test_o9_b22_flagged_by_a_survivor_inside_the_unit(file: str, line: int, expected: bool) -> None:
    assert harness.flagged(_survivor_report(file, line), "calc.add") is expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [("warn", True), ("fail", True), ("pass", False), ("skipped", False), ("error", False)],
)
def test_o9_b22_flagged_needs_a_warn_or_fail_mutation_check(status: str, expected: bool) -> None:
    assert harness.flagged(_survivor_report("src/calc.py", 2, status), "calc.add") is expected


def test_o9_b22_flagged_survivor_needs_the_unit_in_diff_units() -> None:
    report = _survivor_report("src/calc.py", 2)
    assert harness.flagged(report, "calc.twice") is False
    _check(report, "diff.units")["evidence"]["units"] = []
    assert harness.flagged(report, "calc.add") is False


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"checks": []},
        {"checks": "nope"},
        {"checks": [None, 3, "x"]},
        {"checks": [{"id": "differential.behaviour", "status": "warn"}]},
        {"checks": [{"id": "differential.behaviour", "status": "warn", "evidence": []}]},
        {"checks": [{"id": "differential.behaviour", "status": "warn", "evidence": {"units": 5}}]},
        {
            "checks": [
                {"id": "differential.behaviour", "status": "warn", "evidence": {"units": [7]}},
                {
                    "id": "diff.units",
                    "status": "pass",
                    "evidence": {"units": [{"name": "calc.add", "file": "c.py", "lines": ["a"]}]},
                },
                {
                    "id": "mutation.changed_lines",
                    "status": "warn",
                    "evidence": {"survivors": [{"file": "c.py", "line": "2"}, None]},
                },
            ]
        },
    ],
)
def test_o9_b22_flagged_never_raises_on_a_malformed_report(report: dict[str, object]) -> None:
    assert harness.flagged(report, "calc.add") is False


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([], 0.0),
        ([True], 100.0),
        ([False], 0.0),
        ([True, True, False], 66.7),
        ([True, False, False], 33.3),
        ([True] * 6 + [False] * 4, 60.0),
        ([True] * 7 + [False] * 3, 70.0),
    ],
)
def test_o9_b22_score_is_a_percentage_with_one_decimal(values: list[bool], expected: float) -> None:
    results = {f"case_{index}": value for index, value in enumerate(values)}
    assert harness.score(results) == expected


def test_o9_b22_main_prints_the_score_and_fails_below_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.main(["--fixtures", str(tmp_path)]) == 1
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[-1] == "score: 0.0% (0/0), target 60.0%"


def test_o9_b22_main_json_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert harness.main(["--fixtures", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "cases": {},
        "errors": [],
        "flagged": 0,
        "total": 0,
        "score": 0.0,
        "target": 60.0,
    }


def test_o9_b22_main_exit_2_for_bad_arguments_and_bad_fixtures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.main(["--no-such-flag"]) == 2
    assert harness.main(["--help"]) == 0
    capsys.readouterr()
    _fixture(tmp_path, "broken_one", "{")
    assert harness.main(["--fixtures", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("seeded-bugs: ")
    assert "broken_one" in captured.err
    assert captured.out == ""
