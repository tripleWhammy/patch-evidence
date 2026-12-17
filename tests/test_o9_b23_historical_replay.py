"""Bead B23, the historical replay eval."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import pytest
from evals.historical_replay import harness
from evals.historical_replay.harness import PinnedListError, PinnedPr

from tests.o9_support import sample_checks, sample_report

REPOS = ("octo/alpha", "octo/beta", "octo/gamma")
SHA_A = "a" * 40
SHA_B = "b" * 40


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "repo": "octo/alpha",
        "number": 1,
        "base_sha": SHA_A,
        "head_sha": SHA_B,
    }
    entry.update(overrides)
    return entry


def _entries(count: int) -> list[dict[str, Any]]:
    return [
        {
            "repo": REPOS[index % len(REPOS)],
            "number": index + 1,
            "base_sha": f"{index:040x}",
            "head_sha": f"{index + 1000:040x}",
        }
        for index in range(count)
    ]


def _write(tmp_path: Path, payload: object, name: str = "prs.json") -> Path:
    path = tmp_path / name
    text = payload if isinstance(payload, str) else json.dumps(payload)
    path.write_text(text, encoding="utf-8")
    return path


def _pr(number: int, repo: str = "octo/alpha") -> PinnedPr:
    return PinnedPr(repo=repo, number=number, base_sha=SHA_A, head_sha=SHA_B)


def _report(
    status: str = "warn", *, used_seconds: int = 88, budget_skip: bool = False
) -> dict[str, Any]:
    """A report of a 10-minute budget; ``budget_skip`` marks the last stages `skipped: budget`."""
    checks = sample_checks()
    if status == "fail":
        checks[2]["status"] = "fail"
        checks[2]["evidence"]["fail_on"] = ["pre_pass_tests"]
    if budget_skip:
        for check in checks[4:6]:
            check["status"] = "skipped"
            check["evidence"] = {"reason": "budget"}
    return sample_report(
        checks=checks,
        budget={"total_minutes": 10, "used_seconds": used_seconds},
        summary={"status": status, "headline": "replayed"},
    )


def _runner(
    failing: Collection[int] = (),
    over_with_skip: Collection[int] = (),
    over_without_skip: Collection[int] = (),
    raising: Collection[int] = (),
    seen: list[PinnedPr] | None = None,
) -> Callable[[PinnedPr], dict[str, Any]]:
    """A stub for the clone-and-analyse runner, scripted by pull request number."""

    def run(pr: PinnedPr) -> dict[str, Any]:
        if seen is not None:
            seen.append(pr)
        if pr.number in raising:
            raise RuntimeError(f"clone of {pr.repo} failed")
        status = "fail" if pr.number in failing else "warn"
        if pr.number in over_with_skip:
            return _report(status, used_seconds=640, budget_skip=True)
        if pr.number in over_without_skip:
            return _report(status, used_seconds=640)
        return _report(status)

    return run


def test_o9_ac21_replay_of_100_prs_meets_the_fail_and_budget_targets(tmp_path: Path) -> None:
    prs = harness.load_list(_write(tmp_path, _entries(100)))
    assert len(prs) == 100
    assert len({pr.repo for pr in prs}) == 3 == harness.MAX_REPOS
    assert harness.STRICT_FAIL_ON == ("new_test_failures", "pre_pass_tests")
    assert harness.MAX_FAIL_PERCENT == 5.0

    # 5 of 100 end `fail`; four ran over the budget but reported `skipped: budget`.
    summary = harness.replay(prs, _runner(failing=range(1, 6), over_with_skip=(10, 20, 30, 40)))
    assert summary == {
        "total": 100,
        "fail": 5,
        "fail_percent": 5.0,
        "within_budget": 100,
        "within_budget_percent": 100.0,
        "errors": 0,
    }
    assert harness.meets_targets(summary) is True

    six = harness.replay(prs, _runner(failing=range(1, 7), over_with_skip=(10, 20, 30, 40)))
    assert six["fail_percent"] == 6.0
    assert harness.meets_targets(six) is False

    overrun = harness.replay(prs, _runner(failing=range(1, 6), over_without_skip=(50,)))
    assert overrun["fail_percent"] == 5.0
    assert overrun["within_budget_percent"] == 99.0
    assert harness.meets_targets(overrun) is False


def test_o9_b23_load_list_returns_entries_in_file_order(tmp_path: Path) -> None:
    payload = [
        _entry(repo="octo/beta", number=12),
        _entry(repo="octo/alpha", number=3, note="extra keys are ignored"),
        _entry(repo="octo/beta", number=4, base_sha="0" * 40, head_sha="f" * 40),
    ]
    assert harness.load_list(_write(tmp_path, payload)) == [
        PinnedPr(repo="octo/beta", number=12, base_sha=SHA_A, head_sha=SHA_B),
        PinnedPr(repo="octo/alpha", number=3, base_sha=SHA_A, head_sha=SHA_B),
        PinnedPr(repo="octo/beta", number=4, base_sha="0" * 40, head_sha="f" * 40),
    ]


@pytest.mark.parametrize(
    ("payload", "needle"),
    [
        ("{", "prs.json"),
        ("﻿not json at all", "prs.json"),
        ({"repo": "octo/alpha"}, "prs.json"),
        ("7", "prs.json"),
        ([], "empty"),
    ],
    ids=["truncated", "not_json", "object", "number", "empty_list"],
)
def test_o9_b23_load_list_rejects_a_file_that_is_not_a_list(
    tmp_path: Path, payload: object, needle: str
) -> None:
    with pytest.raises(PinnedListError, match=re.escape(needle)):
        harness.load_list(_write(tmp_path, payload))


def test_o9_b23_load_list_rejects_missing_and_oversized_files(tmp_path: Path) -> None:
    with pytest.raises(PinnedListError, match="absent.json"):
        harness.load_list(tmp_path / "absent.json")
    padded = json.dumps([_entry()]) + " " * 1_000_000
    with pytest.raises(PinnedListError, match="too large"):
        harness.load_list(_write(tmp_path, padded, "big.json"))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repo", "noslash"),
        ("repo", "a/b/c"),
        ("repo", ""),
        ("repo", "octo/.."),
        ("repo", "-octo/alpha"),
        ("repo", "octo/al pha"),
        ("repo", 5),
        ("number", True),
        ("number", "7"),
        ("number", 0),
        ("number", -3),
        ("number", 1.5),
        ("number", None),
        ("base_sha", "a" * 39),
        ("base_sha", "A" * 40),
        ("head_sha", "g" * 40),
        ("head_sha", "b" * 41),
        ("head_sha", 12),
    ],
)
def test_o9_b23_load_list_rejects_a_bad_field_and_names_it(
    tmp_path: Path, field: str, value: object
) -> None:
    bad = _entry(number=3)
    bad[field] = value
    payload = [_entry(), _entry(number=2), bad]
    with pytest.raises(PinnedListError) as caught:
        harness.load_list(_write(tmp_path, payload))
    assert str(caught.value).startswith(f"prs[2].{field}")


def test_o9_b23_load_list_rejects_entries_of_the_wrong_shape(tmp_path: Path) -> None:
    with pytest.raises(PinnedListError) as not_object:
        harness.load_list(_write(tmp_path, [_entry(), "octo/alpha#2"]))
    assert str(not_object.value).startswith("prs[1]")

    incomplete = _entry(number=2)
    del incomplete["head_sha"]
    with pytest.raises(PinnedListError) as missing:
        harness.load_list(_write(tmp_path, [_entry(), incomplete]))
    assert str(missing.value).startswith("prs[1].head_sha")


def test_o9_b23_load_list_rejects_duplicates_and_a_fourth_repository(tmp_path: Path) -> None:
    duplicate = [_entry(number=1), _entry(number=2), _entry(number=1)]
    with pytest.raises(PinnedListError) as caught:
        harness.load_list(_write(tmp_path, duplicate))
    assert str(caught.value).startswith("prs[2]")

    other_case = [_entry(repo="Octo/Alpha", number=9), _entry(repo="octo/alpha", number=9)]
    with pytest.raises(PinnedListError) as caught:
        harness.load_list(_write(tmp_path, other_case))
    assert str(caught.value).startswith("prs[1]")

    names = ("a", "b", "c", "B", "d")
    four = [_entry(repo=f"octo/{name}", number=index) for index, name in enumerate(names, 1)]
    with pytest.raises(PinnedListError) as caught:
        harness.load_list(_write(tmp_path, four))
    assert str(caught.value).startswith("prs[4]")

    three = harness.load_list(_write(tmp_path, four[:4]))
    assert [pr.repo for pr in three] == ["octo/a", "octo/b", "octo/c", "octo/B"]


def test_o9_b23_example_list_loads_and_names_no_real_project() -> None:
    example = harness.PINNED.with_name("prs.example.json")
    prs = harness.load_list(example)
    assert len(prs) == 3
    assert all(pr.repo.startswith("example/") for pr in prs)
    assert harness.PINNED.name == "prs.json"


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (_report(), True),
        (_report(used_seconds=600), True),
        (_report(used_seconds=601), False),
        (_report(used_seconds=601, budget_skip=True), True),
        (_report("fail", used_seconds=30), True),
        (sample_report(budget={"total_minutes": 1, "used_seconds": 60}), True),
        (sample_report(budget={"total_minutes": 1, "used_seconds": 61}), False),
        (sample_report(budget={"total_minutes": 0.5, "used_seconds": 31}), False),
        ({}, False),
        ({"budget": "none", "checks": []}, False),
        ({"budget": {"total_minutes": 10}, "checks": "none"}, False),
        ({"budget": {"total_minutes": "10", "used_seconds": "5"}, "checks": [None]}, False),
    ],
    ids=[
        "well_within",
        "exactly_at_the_limit",
        "one_second_over",
        "over_but_skipped_budget",
        "fail_is_not_a_budget_matter",
        "one_minute_at_limit",
        "one_minute_over",
        "half_minute_over",
        "empty",
        "budget_not_an_object",
        "used_seconds_missing",
        "numbers_as_text",
    ],
)
def test_o9_b23_within_budget(report: dict[str, Any], expected: bool) -> None:
    assert harness.within_budget(report) is expected


def test_o9_b23_within_budget_ignores_other_skip_reasons() -> None:
    report = _report(used_seconds=900)
    for check in report["checks"]:
        check["status"] = "skipped"
        check["evidence"] = {"reason": "stage disabled"}
    assert harness.within_budget(report) is False
    report["checks"][3]["evidence"] = {"reason": "budget"}
    assert harness.within_budget(report) is True


def test_o9_b23_replay_calls_the_runner_once_per_pr_in_order() -> None:
    prs = [_pr(7), _pr(3, "octo/beta"), _pr(5)]
    seen: list[PinnedPr] = []
    summary = harness.replay(prs, _runner(failing=(3,), seen=seen))
    assert seen == prs
    assert summary == {
        "total": 3,
        "fail": 1,
        "fail_percent": 33.3,
        "within_budget": 3,
        "within_budget_percent": 100.0,
        "errors": 0,
    }


def test_o9_b23_replay_counts_a_runner_exception_as_an_error_and_goes_on() -> None:
    prs = [_pr(number) for number in range(1, 11)]
    seen: list[PinnedPr] = []
    summary = harness.replay(prs, _runner(failing=(2, 9), raising=(1, 9), seen=seen))
    assert len(seen) == 10
    assert summary == {
        "total": 10,
        "fail": 1,
        "fail_percent": 10.0,
        "within_budget": 8,
        "within_budget_percent": 80.0,
        "errors": 2,
    }
    assert harness.meets_targets(summary) is False


def test_o9_b23_replay_counts_an_unusable_report_as_an_error() -> None:
    returned: dict[int, Any] = {
        1: _report(),
        2: {},
        3: {"summary": "fail"},
        4: {"summary": {"status": 3}},
        5: None,
    }
    summary = harness.replay(
        [_pr(number) for number in returned],
        lambda pr: returned[pr.number],
    )
    assert summary["errors"] == 4
    assert summary["fail"] == 0
    assert summary["within_budget"] == 1
    assert summary["within_budget_percent"] == 20.0


def test_o9_b23_replay_of_nothing_meets_no_target() -> None:
    summary = harness.replay([], _runner())
    assert summary == {
        "total": 0,
        "fail": 0,
        "fail_percent": 0.0,
        "within_budget": 0,
        "within_budget_percent": 0.0,
        "errors": 0,
    }
    assert harness.meets_targets(summary) is False


@pytest.mark.parametrize(
    ("total", "fail_percent", "within_budget_percent", "expected"),
    [
        (100, 5.0, 100.0, True),
        (100, 0.0, 100.0, True),
        (3, 0.0, 100.0, True),
        (100, 5.1, 100.0, False),
        (100, 5.0, 99.9, False),
        (0, 0.0, 100.0, False),
    ],
)
def test_o9_b23_meets_targets(
    total: int, fail_percent: float, within_budget_percent: float, expected: bool
) -> None:
    summary: dict[str, object] = {
        "total": total,
        "fail": round(total * fail_percent / 100),
        "fail_percent": fail_percent,
        "within_budget": round(total * within_budget_percent / 100),
        "within_budget_percent": within_budget_percent,
        "errors": 0,
    }
    assert harness.meets_targets(summary) is expected
    for key in ("total", "fail_percent", "within_budget_percent"):
        partial = {name: value for name, value in summary.items() if name != key}
        assert harness.meets_targets(partial) is False


def test_o9_b23_clone_runner_does_nothing_until_called(tmp_path: Path) -> None:
    runner = harness.clone_runner(tmp_path / "work")
    assert callable(runner)
    assert list(tmp_path.iterdir()) == []


def test_o9_b23_clone_runner_runs_only_in_a_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "work" / "octo__alpha" / ".git").mkdir(parents=True)
    recorded: dict[str, Any] = {}

    def no_git(*args: str) -> None:
        return None

    def fake_analyse(*args: Any, **kwargs: Any) -> dict[str, Any]:
        recorded.update(kwargs)
        return {}

    monkeypatch.setattr(harness, "_git", no_git)
    monkeypatch.setattr(harness.pipeline, "analyse", fake_analyse)
    runner = harness.clone_runner(tmp_path / "work", sandbox_image="img:1")  # pyright: ignore[reportCallIssue]
    runner(PinnedPr("octo/alpha", 1, SHA_A, SHA_B))
    assert recorded["sandbox_mode"] == "container"
    assert recorded["sandbox_image"] == "img:1"


def test_o9_b23_main_without_a_list_says_the_operator_supplies_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.main(["--list", str(tmp_path / "absent.json")]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("historical-replay: ")
    assert "absent.json" in captured.err
    assert "operator" in captured.err
    assert "prs.example.json" in captured.err
    assert captured.out == ""


def test_o9_b23_main_exit_2_for_a_bad_list_or_bad_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.main(["--no-such-flag"]) == 2
    assert harness.main(["--help"]) == 0
    capsys.readouterr()
    bad = _write(tmp_path, [_entry(head_sha="short")])
    assert harness.main(["--list", str(bad), "--workdir", str(tmp_path / "work")]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("historical-replay: prs[0].head_sha")
    assert not (tmp_path / "work").exists(), "nothing is cloned for a list that does not load"


def test_o9_b23_main_needs_a_sandbox_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_network(*args: str) -> None:
        raise RuntimeError("git must not run without a sandbox image")

    monkeypatch.setattr(harness, "_git", no_network)
    path = _write(tmp_path, [_entry()])
    assert harness.main(["--list", str(path), "--workdir", str(tmp_path / "work")]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("historical-replay: ")
    assert "--sandbox-image" in captured.err
    assert captured.out == ""
    assert not (tmp_path / "work").exists(), "nothing is cloned without a sandbox image"
