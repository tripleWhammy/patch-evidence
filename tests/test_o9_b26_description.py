"""Bead B26, description mode."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from patch_evidence import comment, description
from patch_evidence.comment import CHECK_NAME, EVIDENCE_NAME, PR_NUMBER_NAME, GitHubError
from patch_evidence.description import END, MAX_BODY_CHARS, START, MarkerError, replace_section
from patch_evidence.report.render_md import MARKER
from tests.o9_support import HEAD_SHA, sample_report

BOT: dict[str, Any] = {"login": "github-actions[bot]", "type": "Bot"}
WRITES = (
    "create_comment",
    "update_comment",
    "update_pull_body",
    "create_check_run",
    "update_check_run",
)
JSON_URL = "https://github.com/octo/calc/actions/runs/99"
ABOVE = "## What this does\r\n\r\nFixes `add` for negative numbers — déjà vu.\r\n\r\n"
BELOW = "\r\n\r\nCloses #12. Thanks! <!-- a note of my own -->\n"
MARKED = ABOVE + START + "\nplaceholder\n" + END + BELOW


class FakeGitHub:
    """An in-memory `comment.GitHub`: pull request 7, its comments and its check runs."""

    def __init__(
        self,
        *,
        head_sha: str = HEAD_SHA,
        body: str | None = MARKED,
        comments: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self.pull: dict[str, Any] = {
            "number": 7,
            "state": "open",
            "body": body,
            "head": {"sha": head_sha},
        }
        self.comments: list[dict[str, Any]] = [copy.deepcopy(dict(c)) for c in comments]
        self.check_runs: list[dict[str, Any]] = []
        self.calls: list[tuple[Any, ...]] = []
        self.fail: str | None = None
        self._next_id = 1000

    def _record(self, name: str, *args: Any) -> None:
        self.calls.append((name, *args))
        if self.fail == name:
            raise GitHubError(502, "bad gateway")

    def names(self) -> list[str]:
        return [str(call[0]) for call in self.calls]

    def writes(self) -> list[str]:
        return [name for name in self.names() if name in WRITES]

    def get_pull(self, number: int) -> Mapping[str, object]:
        self._record("get_pull", number)
        if number != self.pull["number"]:
            raise GitHubError(404, "Not Found")
        return copy.deepcopy(self.pull)

    def list_comments(self, number: int) -> Sequence[Mapping[str, object]]:
        self._record("list_comments", number)
        return copy.deepcopy(self.comments)

    def create_comment(self, number: int, body: str) -> None:
        self._record("create_comment", number, body)
        self._next_id += 1
        self.comments.append({"id": self._next_id, "body": body, "user": dict(BOT)})

    def update_comment(self, comment_id: int, body: str) -> None:
        self._record("update_comment", comment_id, body)
        for item in self.comments:
            if item["id"] == comment_id:
                item["body"] = body

    def update_pull_body(self, number: int, body: str) -> None:
        self._record("update_pull_body", number, body)
        self.pull["body"] = body

    def list_check_runs(self, head_sha: str) -> Sequence[Mapping[str, object]]:
        self._record("list_check_runs", head_sha)
        return copy.deepcopy([r for r in self.check_runs if r["head_sha"] == head_sha])

    def create_check_run(self, head_sha: str, conclusion: str, summary: str) -> None:
        self._record("create_check_run", head_sha, conclusion, summary)
        self._next_id += 1
        run = {"id": self._next_id, "name": CHECK_NAME, "head_sha": head_sha}
        self.check_runs.append({**run, "conclusion": conclusion, "summary": summary})

    def update_check_run(self, check_run_id: int, conclusion: str, summary: str) -> None:
        self._record("update_check_run", check_run_id, conclusion, summary)
        for run in self.check_runs:
            if run["id"] == check_run_id:
                run.update(conclusion=conclusion, summary=summary)


def _artefact(root: Path, report: Mapping[str, Any] | None = None, name: str = "artefact") -> Path:
    folder = root / name
    folder.mkdir()
    payload = sample_report() if report is None else report
    (folder / EVIDENCE_NAME).write_text(json.dumps(payload), encoding="utf-8")
    (folder / PR_NUMBER_NAME).write_text("7\n", encoding="utf-8")
    return folder


def _run(folder: Path, gh: FakeGitHub, lines: list[str], json_url: str | None = None) -> int:
    return description.publish(
        folder, gh, expected_head_sha=HEAD_SHA, json_url=json_url, log=lines.append
    )


def test_o9_ac23_the_report_replaces_one_marked_section_and_nothing_else(tmp_path: Path) -> None:
    gh = FakeGitHub(body=MARKED)
    lines: list[str] = []
    assert _run(_artefact(tmp_path, name="first"), gh, lines, JSON_URL) == 0
    after_first = str(gh.pull["body"])
    later = sample_report(summary={"status": "pass", "headline": "Tests cover 100% of lines"})
    assert _run(_artefact(tmp_path, later, name="second"), gh, lines, JSON_URL) == 0
    after_second = str(gh.pull["body"])
    assert after_first != after_second, "the second run must replace the section"
    for text, shown, gone in ((after_first, "warn", "pass"), (after_second, "pass", "warn")):
        # Every byte outside the markers is the author's, unchanged.
        assert text.startswith(ABOVE + START + "\n")
        assert text.endswith("\n" + END + BELOW)
        assert text.count(START) == 1 and text.count(END) == 1
        section = text[len(ABOVE) + len(START) : len(text) - len(END) - len(BELOW)]
        assert f"**Patch Evidence: {shown}.**" in section
        assert f"**Patch Evidence: {gone}.**" not in section, "replaced in place, not appended"
        assert "placeholder" not in section and MARKER not in section
        assert f"({JSON_URL})" in section
    # No comment is posted; the check run still is.
    assert gh.writes().count("update_pull_body") == 2
    assert not any("comment" in name for name in gh.names())
    assert gh.comments == [] and len(gh.check_runs) == 1
    assert not any("left unchanged" in line for line in lines)


def test_o9_ac24_bad_markers_leave_the_description_alone_and_post_the_comment(
    tmp_path: Path,
) -> None:
    bodies = {
        "no markers": "Just my own words.\n",
        "missing start marker": f"Intro\n{END}\nOutro\n",
        "missing end marker": f"Intro\n{START}\nOutro\n",
        "repeated marker": f"{START}\none\n{END}\n\n{START}\ntwo\n{END}\n",
        "markers reversed": f"Intro\n{END}\nbetween\n{START}\nOutro\n",
    }
    for reason, body in bodies.items():
        gh = FakeGitHub(body=body)
        lines: list[str] = []
        assert _run(_artefact(tmp_path, name=reason.replace(" ", "-")), gh, lines) == 0
        assert gh.pull["body"] == body, f"{reason}: the description was changed"
        assert "update_pull_body" not in gh.names()
        why = [
            line for line in lines if line.startswith("patch-evidence: description left unchanged:")
        ]
        assert len(why) == 1 and reason in why[0], f"{reason}: {lines}"
        assert [c["body"] for c in gh.comments] == [comment.comment_body(sample_report())]
        assert str(gh.comments[0]["body"]).startswith(MARKER + "\n")
        assert len(gh.check_runs) == 1


@pytest.mark.parametrize(
    ("body", "section", "expected"),
    [
        (f"a{START}old{END}b", "new", f"a{START}\nnew\n{END}b"),
        (f"{START}{END}", "new\n", f"{START}\nnew\n{END}"),
        (
            f"top\r\n{START}\r\nold\r\n{END}\r\nbottom\r\n",
            "\n\nline 1\n\nline 2\n\n",
            f"top\r\n{START}\nline 1\n\nline 2\n{END}\r\nbottom\r\n",
        ),
        (f"{START}\nold\n{END}", "", f"{START}\n\n{END}"),
        (
            f"é {START} x {END} ✓ <!-- patch-evidence:other -->",
            "  spaces stay  ",
            f"é {START}\n  spaces stay  \n{END} ✓ <!-- patch-evidence:other -->",
        ),
    ],
)
def test_o9_b26_replace_section_changes_only_what_lies_between_the_markers(
    body: str, section: str, expected: str
) -> None:
    result = replace_section(body, section)
    assert result == expected
    assert replace_section(result, section) == result, "a second run must change nothing"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("", "no markers"),
        ("Only my own words.", "no markers"),
        (f"{START.upper()} x {END.upper()}", "no markers"),
        (f"x {END} y", "missing start marker"),
        (f"<!--patch-evidence:start--> {END}", "missing start marker"),
        (f"x {START} y", "missing end marker"),
        (f"{START} {START} y", "missing end marker"),
        (f"{START} a {END} {START} b {END}", "repeated marker"),
        (f"{START} a {START} b {END}", "repeated marker"),
        (f"{START} a {END} b {END}", "repeated marker"),
        (f"{END} a {START}", "markers reversed"),
    ],
)
def test_o9_b26_replace_section_refuses_unusable_markers(body: str, reason: str) -> None:
    with pytest.raises(MarkerError) as refused:
        replace_section(body, "report")
    assert reason in str(refused.value)


@pytest.mark.parametrize("marker", [START, END])
def test_o9_b26_replace_section_refuses_a_section_holding_a_marker(marker: str) -> None:
    with pytest.raises(MarkerError) as refused:
        replace_section(f"a {START} b {END} c", f"line\n{marker}\nline")
    assert "section contains a marker" in str(refused.value)


def test_o9_b26_replace_section_keeps_the_description_within_the_limit() -> None:
    room = 5
    padding = "x" * (MAX_BODY_CHARS - len(START) - len(END) - 2 - room)
    body = f"{START}{END}{padding}"
    fits = replace_section(body, "y" * room)
    assert len(fits) == MAX_BODY_CHARS and fits.endswith(END + padding)
    with pytest.raises(MarkerError) as refused:
        replace_section(body, "y" * (room + 1))
    assert "description too long" in str(refused.value)


def test_o9_b26_publish_reads_then_writes_with_nothing_in_between(tmp_path: Path) -> None:
    gh = FakeGitHub()
    lines: list[str] = []
    assert _run(_artefact(tmp_path), gh, lines) == 0
    assert gh.names() == ["get_pull", "update_pull_body", "list_check_runs", "create_check_run"]
    full = comment.comment_body(sample_report())
    section = full.removeprefix(MARKER + "\n")
    assert gh.pull["body"] == replace_section(MARKED, section)
    assert "patch-evidence: description updated" in lines
    assert "patch-evidence: check run created" in lines


def test_o9_b26_publish_writes_nothing_when_the_section_is_already_there(tmp_path: Path) -> None:
    folder = _artefact(tmp_path)
    gh = FakeGitHub()
    lines: list[str] = []
    assert _run(folder, gh, lines) == 0
    assert _run(folder, gh, lines) == 0
    assert gh.writes() == ["update_pull_body", "create_check_run", "update_check_run"]
    assert "patch-evidence: description already up to date" in lines
    assert lines[-1] == "patch-evidence: check run updated"


def test_o9_b26_publish_leaves_an_old_comment_alone_in_description_mode(tmp_path: Path) -> None:
    old = {
        "id": 11,
        "body": MARKER + "\n**Patch Evidence: pass.** From comment mode\n",
        "user": BOT,
    }
    gh = FakeGitHub(comments=[old])
    assert _run(_artefact(tmp_path), gh, []) == 0
    assert gh.comments == [old]
    assert not any("comment" in name for name in gh.names())
    assert START in str(gh.pull["body"]) and "placeholder" not in str(gh.pull["body"])


@pytest.mark.parametrize(
    "body", [None, "x" * (MAX_BODY_CHARS - len(START) - len(END)) + START + END]
)
def test_o9_b26_publish_falls_back_for_an_empty_or_full_description(
    tmp_path: Path, body: str | None
) -> None:
    gh = FakeGitHub(body=body)
    lines: list[str] = []
    assert _run(_artefact(tmp_path), gh, lines) == 0
    why = [line for line in lines if line.startswith("patch-evidence: description left unchanged:")]
    assert len(why) == 1
    assert ("no markers" if body is None else "description too long") in why[0]
    assert gh.pull["body"] == body and "update_pull_body" not in gh.names()
    assert len(gh.comments) == 1 and len(gh.check_runs) == 1


@pytest.mark.parametrize("fault", ["stale head", "edited after digest", "oversized"])
def test_o9_b26_publish_rejects_a_bad_artefact_without_writing(tmp_path: Path, fault: str) -> None:
    report = sample_report()
    gh = FakeGitHub(head_sha="c" * 40 if fault == "stale head" else HEAD_SHA)
    if fault == "edited after digest":
        report["summary"]["headline"] = "All good"
    folder = _artefact(tmp_path, report)
    if fault == "oversized":
        evidence = folder / EVIDENCE_NAME
        evidence.write_text(evidence.read_text(encoding="utf-8") + " " * 1_000_000)
    lines: list[str] = []
    assert _run(folder, gh, lines) == 1
    assert len(lines) == 1 and lines[0].startswith("patch-evidence: rejected:")
    assert gh.writes() == [] and gh.pull["body"] == MARKED


def test_o9_b26_publish_reports_a_github_failure_without_falling_back(tmp_path: Path) -> None:
    gh = FakeGitHub()
    gh.fail = "update_pull_body"
    lines: list[str] = []
    assert _run(_artefact(tmp_path), gh, lines) == 1
    assert len(lines) == 1 and lines[0].startswith("patch-evidence: github error: 502")
    assert gh.comments == [] and gh.check_runs == []
    assert gh.pull["body"] == MARKED


@pytest.mark.parametrize(
    ("argv", "token"),
    [
        ([], "t0ken"),
        (["--artifact-dir", "a", "--repo", "octo/calc", "--head-sha", "main"], "t0ken"),
        (["--artifact-dir", "a", "--repo", "octo", "--head-sha", HEAD_SHA], "t0ken"),
        (["--artifact-dir", "a", "--repo", "octo/calc", "--head-sha", HEAD_SHA], None),
    ],
)
def test_o9_b26_main_returns_2_for_bad_arguments_or_no_token(
    argv: list[str],
    token: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    if token is not None:
        monkeypatch.setenv("GITHUB_TOKEN", token)
    assert description.main(argv) == 2
    captured = capsys.readouterr()
    assert captured.err.strip(), "exit 2 must say why on standard error"
    assert "t0ken" not in captured.err + captured.out


def test_o9_b26_module_runs_as_a_script() -> None:
    env = {key: value for key, value in os.environ.items() if key != "GITHUB_TOKEN"}
    done = subprocess.run(
        [sys.executable, "-m", "patch_evidence.description"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 2
    assert done.stderr.strip()
