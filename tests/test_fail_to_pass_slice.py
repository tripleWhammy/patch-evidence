"""The first slice: `patch-evidence run` and `tests.fail_to_pass` on fixture git repositories."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from patch_evidence import cli
from patch_evidence.report.digest import report_digest
from patch_evidence.report.render_md import MAX_LINES, escape, render

BUGGY = "def add(a, b):\n    return a - b\n\n\ndef twice(a):\n    return a * 2\n"
FIXED = BUGGY.replace("a - b", "a + b")
TEST_ADD = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
TEST_TWICE = "from calc import twice\n\n\ndef test_twice():\n    assert twice(2) == 4\n"
TEST_BOTH = (
    "from calc import add, twice\n\n\ndef test_add():\n    assert add(2, 3) == 5\n\n\n"
    "def test_twice():\n    assert twice(2) == 4\n"
)
TEST_WRONG = "from calc import add\n\n\ndef test_wrong():\n    assert add(2, 3) == 6\n"
TEST_NEW_MODULE = "from fresh import one\n\n\ndef test_one():\n    assert one() == 1\n"


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)


def _repo(tmp_path: Path, pr_files: dict[str, str]) -> Path:
    """A repository with a buggy `calc.py` on `main` and `pr_files` committed on branch `pr`."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "calc.py").write_text(BUGGY, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    for rel, text in pr_files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    return repo


def _run(repo: Path, out: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(
        ["run", "--path", str(repo), "--base", "main", "--head", "pr", "--out", str(out), *extra]
    )
    return code, json.loads((out / "evidence.json").read_text(encoding="utf-8"))


def _check(report: dict[str, Any]) -> dict[str, Any]:
    (check,) = [c for c in report["checks"] if c["id"] == "tests.fail_to_pass"]
    return check


def test_pre_ac_01_a_test_that_fails_on_base_and_passes_on_head_is_valid(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED, "tests/test_calc.py": TEST_ADD})
    code, report = _run(repo, tmp_path / "out")
    check = _check(report)
    assert code == 0
    assert check["status"] == "pass"
    assert check["evidence"]["tests"] == [{"id": "tests.test_calc::test_add", "verdict": "valid"}]
    assert report["summary"]["status"] == "pass"
    assert report["schema"] == "https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1"
    assert len(report["head_sha"]) == 40 and len(report["base_sha"]) == 40
    assert report["report_digest"] == report_digest(report)


def test_pre_ac_02_a_test_that_already_passes_on_base_is_pre_pass(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED, "tests/test_calc.py": TEST_TWICE})
    code, report = _run(repo, tmp_path / "out")
    check = _check(report)
    assert code == 0
    assert check["status"] == "warn"
    assert check["evidence"]["pre_pass"] == 1
    assert check["evidence"]["tests"][0]["verdict"] == "pre_pass"


def test_pre_ac_03_fail_on_pre_pass_tests_fails_the_run(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED, "tests/test_calc.py": TEST_TWICE})
    code, report = _run(repo, tmp_path / "out", "--fail-on", "pre_pass_tests")
    check = _check(report)
    assert code == 1
    assert check["status"] == "fail"
    assert check["evidence"]["fail_on"] == ["pre_pass_tests"]
    assert report["summary"]["status"] == "fail"


def test_a_test_that_fails_on_head_is_broken(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED, "tests/test_calc.py": TEST_WRONG})
    _, report = _run(repo, tmp_path / "out")
    assert _check(report)["status"] == "warn"
    assert _check(report)["evidence"]["broken"] == 1


def test_a_test_of_a_new_module_cannot_run_on_base(tmp_path: Path) -> None:
    files = {"fresh.py": "def one():\n    return 1\n", "tests/test_fresh.py": TEST_NEW_MODULE}
    _, report = _run(_repo(tmp_path, files), tmp_path / "out")
    check = _check(report)
    assert check["status"] == "warn"
    assert check["evidence"]["error"] == 1
    assert check["evidence"]["tests"][0]["verdict"] == "error"


def test_source_change_without_tests_warns_and_no_python_change_skips(tmp_path: Path) -> None:
    _, report = _run(_repo(tmp_path / "a", {"calc.py": FIXED}), tmp_path / "out-a")
    assert _check(report)["status"] == "warn"
    assert _check(report)["evidence"]["reason"] == "no added or changed tests"
    _, report = _run(_repo(tmp_path / "b", {"README.md": "hello\n"}), tmp_path / "out-b")
    assert _check(report)["status"] == "skipped"


def test_pre_ac_11_two_runs_give_the_same_digest(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED, "tests/test_calc.py": TEST_BOTH})
    _, first = _run(repo, tmp_path / "one")
    _, second = _run(repo, tmp_path / "two")
    assert first["report_digest"] == second["report_digest"]
    assert {t["verdict"] for t in _check(first)["evidence"]["tests"]} == {"valid", "pre_pass"}


def test_the_checkout_is_left_as_it_was(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED, "tests/test_calc.py": TEST_ADD})
    _run(repo, tmp_path / "out")
    listing = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True, check=True
    )
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert len(listing.stdout.strip().splitlines()) == 1
    assert status.stdout == ""


def test_an_unknown_ref_is_a_tool_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED})
    code = cli.main(["run", "--path", str(repo), "--base", "nope", "--head", "pr"])
    assert code == 2
    assert "patch-evidence:" in capsys.readouterr().err


def test_comment_is_short_and_escapes_repository_text(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"calc.py": FIXED, "tests/test_calc.py": TEST_ADD})
    _, report = _run(repo, tmp_path / "out")
    _check(report)["evidence"]["tests"] = [
        {"id": f"t::<img src=x onerror=alert(1)>|{n}", "verdict": "valid"} for n in range(60)
    ]
    text = render(report)
    assert len(text.splitlines()) <= MAX_LINES
    assert "<img" not in text
    assert re.search(r"and \d+ more", text)
    assert escape("a|b `c`") == "a\\|b \\`c\\`"


def test_untouched_tests_in_a_changed_file_are_not_judged(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"tests/test_calc.py": TEST_TWICE})
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--ff-only", "pr")
    _git(repo, "checkout", "-q", "-B", "pr")
    (repo / "calc.py").write_text(FIXED, encoding="utf-8")
    added = "\n\ndef test_add():\n    from calc import add\n\n    assert add(2, 3) == 5\n"
    (repo / "tests" / "test_calc.py").write_text(TEST_TWICE + added, encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "fix add")
    _, report = _run(repo, tmp_path / "out")
    evidence = _check(report)["evidence"]
    assert evidence["tests"] == [{"id": "tests.test_calc::test_add", "verdict": "valid"}]
    assert evidence["unchanged"] == 1
    assert _check(report)["status"] == "pass"


def test_a_changed_helper_puts_every_test_in_the_file_back_in_scope() -> None:
    from patch_evidence.adapters.python.fail_to_pass import untouched_tests

    base = "X = 1\n\n\ndef test_a():\n    assert X\n\n\nclass TestB:\n    def test_c(self):\n        pass\n"
    assert untouched_tests(base, base) == {"test_a", "TestB.test_c"}
    assert untouched_tests(base, base.replace("X = 1", "X = 2")) == set()
    assert untouched_tests(base, base.replace("assert X", "assert not X")) == {"TestB.test_c"}
    assert untouched_tests(base, "def broken(:\n") == set()
