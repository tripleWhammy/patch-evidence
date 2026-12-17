"""Bead B19, the comment publisher."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from patch_evidence import comment
from patch_evidence.comment import (
    CHECK_NAME,
    EVIDENCE_NAME,
    MAX_ARTEFACT_BYTES,
    MAX_COMMENT_PAGES,
    PR_NUMBER_NAME,
    Artefact,
    ArtefactError,
    GitHubError,
    RestGitHub,
    check_conclusion,
    comment_body,
    load_artefact,
    publish,
    upsert_check_run,
    upsert_comment,
    verify_pull,
)
from patch_evidence.report.digest import report_digest
from patch_evidence.report.render_md import MARKER, MAX_LINES
from tests.o9_support import HEAD_SHA, sample_report

TOKEN = "ghs_0123456789abcdefTOKEN"
BOT: dict[str, Any] = {"login": "github-actions[bot]", "type": "Bot"}
PERSON: dict[str, Any] = {"login": "mallory", "type": "User"}
WRITES = (
    "create_comment",
    "update_comment",
    "update_pull_body",
    "create_check_run",
    "update_check_run",
)
JSON_URL = "https://github.com/octo/calc/actions/runs/99"
HEADLINE = str(sample_report()["summary"]["headline"])


class FakeGitHub:
    """An in-memory `comment.GitHub`: pull request 7, its comments and its check runs."""

    def __init__(
        self,
        *,
        head_sha: str = HEAD_SHA,
        body: str | None = "",
        comments: Sequence[Mapping[str, Any]] = (),
        check_runs: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self.pull: dict[str, Any] = {
            "number": 7,
            "state": "open",
            "body": body,
            "head": {"sha": head_sha},
        }
        self.comments: list[dict[str, Any]] = [copy.deepcopy(dict(c)) for c in comments]
        self.check_runs: list[dict[str, Any]] = [copy.deepcopy(dict(r)) for r in check_runs]
        self.calls: list[tuple[Any, ...]] = []
        self.fail: str | None = None
        self.fail_message = "boom"
        self._next_id = 1000

    def _record(self, name: str, *args: Any) -> None:
        self.calls.append((name, *args))
        if self.fail == name:
            raise GitHubError(500, self.fail_message)

    def writes(self) -> list[str]:
        return [str(call[0]) for call in self.calls if call[0] in WRITES]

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
        found = [c for c in self.comments if c["id"] == comment_id]
        if not found:
            raise GitHubError(404, "Not Found")
        found[0]["body"] = body

    def update_pull_body(self, number: int, body: str) -> None:
        self._record("update_pull_body", number, body)
        self.pull["body"] = body

    def list_check_runs(self, head_sha: str) -> Sequence[Mapping[str, object]]:
        self._record("list_check_runs", head_sha)
        return copy.deepcopy([r for r in self.check_runs if r.get("head_sha") == head_sha])

    def create_check_run(self, head_sha: str, conclusion: str, summary: str) -> None:
        self._record("create_check_run", head_sha, conclusion, summary)
        self._next_id += 1
        run = {"id": self._next_id, "name": CHECK_NAME, "head_sha": head_sha}
        self.check_runs.append({**run, "conclusion": conclusion, "summary": summary})

    def update_check_run(self, check_run_id: int, conclusion: str, summary: str) -> None:
        self._record("update_check_run", check_run_id, conclusion, summary)
        found = [r for r in self.check_runs if r["id"] == check_run_id]
        if not found:
            raise GitHubError(404, "Not Found")
        found[0].update(conclusion=conclusion, summary=summary)


class ScriptedSend:
    """A `Send` that answers from a script and records each request."""

    def __init__(self, *answers: tuple[int, Mapping[str, str], bytes] | OSError) -> None:
        self.answers = list(answers)
        self.requests: list[tuple[str, str, bytes | None, dict[str, str]]] = []

    def __call__(
        self, method: str, url: str, body: bytes | None, headers: Mapping[str, str]
    ) -> Any:
        self.requests.append((method, url, body, dict(headers)))
        answer = self.answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer


def _ok(payload: object, status: int = 200) -> tuple[int, Mapping[str, str], bytes]:
    return status, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8")


def _redigest(report: dict[str, Any]) -> dict[str, Any]:
    report["report_digest"] = report_digest(report)
    return report


def _artefact(
    root: Path,
    report: Mapping[str, Any] | None = None,
    *,
    pr_number: bytes | None = b"7\n",
    name: str = "artefact",
) -> Path:
    folder = root / name
    folder.mkdir()
    payload = sample_report() if report is None else report
    (folder / EVIDENCE_NAME).write_text(json.dumps(payload), encoding="utf-8")
    if pr_number is not None:
        (folder / PR_NUMBER_NAME).write_bytes(pr_number)
    return folder


def _one_line(message: str, limit: int) -> bool:
    return len(message) <= limit and not any(ord(char) < 32 for char in message)


def test_o9_ac15_hostile_artefacts_are_rejected_or_posted_escaped(tmp_path: Path) -> None:
    # 1. Over 1 MB: valid JSON padded with spaces, so only the size is wrong.
    oversized = _artefact(tmp_path, name="oversized")
    evidence = oversized / EVIDENCE_NAME
    evidence.write_text(evidence.read_text(encoding="utf-8") + " " * MAX_ARTEFACT_BYTES)
    # 2. Fails the schema: an unknown status, digest recomputed so only the schema is wrong.
    wrong = sample_report()
    wrong["summary"]["status"] = "great"
    invalid = _artefact(tmp_path, _redigest(wrong), name="invalid")
    for folder, word in ((oversized, "too large"), (invalid, "schema")):
        gh = FakeGitHub()
        lines: list[str] = []
        assert publish(folder, gh, expected_head_sha=HEAD_SHA, log=lines.append) == 1
        assert len(lines) == 1, lines
        assert lines[0].startswith("patch-evidence: rejected:") and word in lines[0]
        assert gh.writes() == [] and gh.comments == [] and gh.check_runs == []
    # 3. A headline carrying HTML: valid otherwise, so it is posted, escaped.
    attack = "<img src=x onerror=alert(1)>"
    hostile = _artefact(
        tmp_path, sample_report(summary={"status": "warn", "headline": attack}), name="hostile"
    )
    gh = FakeGitHub()
    lines = []
    assert publish(hostile, gh, expected_head_sha=HEAD_SHA, log=lines.append) == 0
    assert len(gh.comments) == 1
    body = str(gh.comments[0]["body"])
    assert body.startswith(MARKER + "\n")
    assert "<img" not in body and "&lt;img" in body
    assert len(gh.check_runs) == 1 and "<" not in str(gh.check_runs[0]["summary"])
    assert not any(line.startswith("patch-evidence: rejected") for line in lines)


def test_o9_ac16_a_new_push_updates_the_one_comment_in_place(tmp_path: Path) -> None:
    new_head = "c" * 40
    old_body = MARKER + "\n**Patch Evidence: pass.** The report for the previous push\n"
    human = {"id": 5, "body": "Looks good to me", "user": {"login": "alice", "type": "User"}}
    gh = FakeGitHub(head_sha=new_head, comments=[human, {"id": 11, "body": old_body, "user": BOT}])
    folder = _artefact(tmp_path, sample_report(head_sha=new_head))
    lines: list[str] = []
    done = publish(folder, gh, expected_head_sha=new_head, json_url=JSON_URL, log=lines.append)
    assert done == 0
    marked = [c for c in gh.comments if str(c["body"]).startswith(MARKER)]
    assert len(marked) == 1 and marked[0]["id"] == 11, "exactly one comment, the existing one"
    body = str(marked[0]["body"])
    assert body != old_body and "c" * 10 in body
    assert len(body.splitlines()) <= MAX_LINES == 40
    assert f"({JSON_URL})" in body, "the link to the full JSON is missing"
    assert gh.comments[0] == human and len(gh.comments) == 2
    assert [name for name in gh.writes() if "comment" in name] == ["update_comment"]


def test_o9_b19_load_artefact_reads_only_the_two_files(tmp_path: Path) -> None:
    folder = _artefact(tmp_path)
    (folder / "evidence.md").write_text("<script>alert(1)</script>", encoding="utf-8")
    script = folder / "run.sh"
    script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)
    (folder / "dangling").symlink_to(tmp_path / "nowhere")
    (folder / "nested").mkdir()
    artefact = load_artefact(folder)
    assert isinstance(artefact, Artefact)
    assert artefact.pr == 7 and artefact.report == sample_report()
    # No trailing newline is fine, and a local-style report (`pr: null`) takes the file's number.
    local = _artefact(tmp_path, sample_report(pr=None), pr_number=b"4294967295", name="local")
    assert load_artefact(local).pr == 4294967295


def _bad_evidence(folder: Path, case: str) -> None:
    evidence = folder / EVIDENCE_NAME
    report = sample_report()
    if case == "missing":
        evidence.unlink()
    elif case == "folder":
        evidence.unlink()
        evidence.mkdir()
    elif case == "empty":
        evidence.write_bytes(b"")
    elif case == "not json":
        evidence.write_text('{"schema": ', encoding="utf-8")
    elif case == "not utf-8":
        evidence.write_bytes(b'{"schema": "\xff\xfe"}')
    elif case == "too deep":
        evidence.write_text("[" * 200_000, encoding="utf-8")
    elif case == "a list":
        evidence.write_text("[1, 2]", encoding="utf-8")
    elif case == "short sha":
        report["head_sha"] = "b" * 39
        evidence.write_text(json.dumps(_redigest(report)), encoding="utf-8")
    elif case == "log injection":
        report["repo"] = "octo/calc\n::error::owned\r\n" + "x" * 5000
        evidence.write_text(json.dumps(_redigest(report)), encoding="utf-8")
    elif case == "edited after digest":
        report["summary"]["headline"] = "All good"
        evidence.write_text(json.dumps(report), encoding="utf-8")
    else:
        raise AssertionError(case)


@pytest.mark.parametrize(
    ("case", "word"),
    [
        ("missing", "missing"),
        ("folder", "not a regular file"),
        ("empty", "not valid JSON"),
        ("not json", "not valid JSON"),
        ("not utf-8", "not valid JSON"),
        ("too deep", "not valid JSON"),
        ("a list", "not a JSON object"),
        ("short sha", "schema"),
        ("log injection", "schema"),
        ("edited after digest", "digest mismatch"),
    ],
)
def test_o9_b19_load_artefact_rejects_bad_evidence(tmp_path: Path, case: str, word: str) -> None:
    folder = _artefact(tmp_path)
    _bad_evidence(folder, case)
    with pytest.raises(ArtefactError) as rejected:
        load_artefact(folder)
    message = str(rejected.value)
    assert word in message
    assert _one_line(message, 300), "the message must be one short line"


@pytest.mark.parametrize(
    ("content", "word"),
    [
        (None, "missing"),
        (b"", "bad pr_number"),
        (b"\n", "bad pr_number"),
        (b"0", "bad pr_number"),
        (b"07", "bad pr_number"),
        (b" 7", "bad pr_number"),
        (b"7 ", "bad pr_number"),
        (b"7\n\n", "bad pr_number"),
        (b"7\r\n", "bad pr_number"),
        (b"-7", "bad pr_number"),
        (b"+7", "bad pr_number"),
        (b"7.0", "bad pr_number"),
        (b"7; rm -rf /", "bad pr_number"),
        (b"12345678901", "bad pr_number"),
        ("７".encode(), "bad pr_number"),
        (b"\xff", "bad pr_number"),
        (b"8\n", "does not match"),
        (b"7" * (MAX_ARTEFACT_BYTES + 1), "too large"),
    ],
)
def test_o9_b19_load_artefact_rejects_bad_pr_number(
    tmp_path: Path, content: bytes | None, word: str
) -> None:
    folder = _artefact(tmp_path, pr_number=content)
    with pytest.raises(ArtefactError) as rejected:
        load_artefact(folder)
    assert word in str(rejected.value)
    assert _one_line(str(rejected.value), 300)


@pytest.mark.parametrize("name", [EVIDENCE_NAME, PR_NUMBER_NAME])
def test_o9_b19_load_artefact_refuses_a_symlinked_file(tmp_path: Path, name: str) -> None:
    real = _artefact(tmp_path, name="real")
    folder = _artefact(tmp_path, name="linked")
    (folder / name).unlink()
    (folder / name).symlink_to(real / name)
    with pytest.raises(ArtefactError) as rejected:
        load_artefact(folder)
    assert "not a regular file" in str(rejected.value)
    with pytest.raises(ArtefactError) as absent:
        load_artefact(tmp_path / "no-such-folder")
    assert "missing" in str(absent.value)


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [
        ("fail", "failure"),
        ("error", "neutral"),
        ("warn", "neutral"),
        ("pass", "neutral"),
        ("skipped", "neutral"),
    ],
)
def test_o9_b19_check_conclusion_fails_only_on_fail(status: str, conclusion: str) -> None:
    report = sample_report(summary={"status": status, "headline": "Nothing to check"})
    assert check_conclusion(report) == conclusion


def test_o9_b19_comment_body_is_the_trusted_rendering_with_a_json_link() -> None:
    report = sample_report()
    plain = comment_body(report)
    assert plain.startswith(MARKER + "\n")
    assert len(plain.splitlines()) <= MAX_LINES
    assert "Full JSON" not in plain
    linked = comment_body(report, JSON_URL)
    assert f"({JSON_URL})" in linked and "Full JSON" in linked
    assert linked.startswith(MARKER + "\n") and len(linked.splitlines()) <= MAX_LINES


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://example.invalid/evidence.json",
        "javascript:alert(1)",
        "//example.invalid/evidence.json",
        "https://example.invalid/a) [click](https://evil.invalid/",
        "https://example.invalid/a b",
        "https://example.invalid/<script>",
        'https://example.invalid/"onmouseover="x',
        "https://example.invalid/a\nb",
        "https://example.invalid/" + "a" * 2000,
    ],
)
def test_o9_b19_comment_body_leaves_out_an_unsafe_link(url: str) -> None:
    report = sample_report()
    assert comment_body(report, url) == comment_body(report)


def test_o9_b19_verify_pull_ties_the_report_to_the_run_and_the_pull_request(
    tmp_path: Path,
) -> None:
    artefact = load_artefact(_artefact(tmp_path))
    gh = FakeGitHub()
    pull = verify_pull(gh, artefact, HEAD_SHA)
    assert pull["head"] == {"sha": HEAD_SHA}
    assert gh.calls == [("get_pull", 7)]
    # The report is for another commit than the workflow run: refused before any API call.
    gh = FakeGitHub()
    with pytest.raises(ArtefactError) as foreign:
        verify_pull(gh, artefact, "d" * 40)
    assert "stale or foreign report" in str(foreign.value) and gh.calls == []
    # The pull request named by the artefact has another head (moved on, or not this PR).
    gh = FakeGitHub(head_sha="e" * 40)
    with pytest.raises(ArtefactError) as stale:
        verify_pull(gh, artefact, HEAD_SHA)
    assert "stale or foreign report" in str(stale.value) and gh.writes() == []
    # A number that is no pull request of this repository is GitHub's error, not hidden.
    with pytest.raises(GitHubError) as unknown:
        verify_pull(FakeGitHub(), Artefact(report=artefact.report, pr=8), HEAD_SHA)
    assert unknown.value.status == 404


def test_o9_b19_upsert_comment_creates_once_then_updates_the_oldest() -> None:
    gh = FakeGitHub()
    assert upsert_comment(gh, 7, MARKER + "\nfirst\n") == "created"
    assert [c["body"] for c in gh.comments] == [MARKER + "\nfirst\n"]
    assert upsert_comment(gh, 7, MARKER + "\nsecond\n") == "updated"
    assert [c["body"] for c in gh.comments] == [MARKER + "\nsecond\n"]
    # Two of ours (a race left a duplicate): the lowest id is updated, the other is left alone.
    gh = FakeGitHub(
        comments=[
            {"id": 30, "body": MARKER + "\nnewer\n", "user": BOT},
            {"id": 9, "body": "quoting " + MARKER, "user": BOT},
            {"id": 20, "body": MARKER + "\nolder\n", "user": BOT},
        ]
    )
    assert upsert_comment(gh, 7, MARKER + "\nthird\n") == "updated"
    assert {c["id"]: c["body"] for c in gh.comments} == {
        30: MARKER + "\nnewer\n",
        9: "quoting " + MARKER,
        20: MARKER + "\nthird\n",
    }
    assert gh.writes() == ["update_comment"]


def test_o9_b19_upsert_comment_never_adopts_a_persons_marker_comment() -> None:
    squatted = {"id": 3, "body": MARKER + "\n**Patch Evidence: pass.** Trust me\n", "user": PERSON}
    gh = FakeGitHub(comments=[squatted])
    assert upsert_comment(gh, 7, MARKER + "\nreal\n") == "created"
    assert gh.comments[0] == squatted, "a person's comment must never be edited"
    assert gh.writes() == ["create_comment"]
    assert upsert_comment(gh, 7, MARKER + "\nreal 2\n") == "updated"
    assert gh.comments[0] == squatted and gh.comments[1]["body"] == MARKER + "\nreal 2\n"


def test_o9_b19_upsert_check_run_creates_then_updates_the_named_run() -> None:
    report = sample_report()
    gh = FakeGitHub()
    assert upsert_check_run(gh, report) == "created"
    assert gh.calls == [
        ("list_check_runs", HEAD_SHA),
        ("create_check_run", HEAD_SHA, "neutral", HEADLINE),
    ]
    failing = sample_report(summary={"status": "fail", "headline": "<b>New</b> test failures: 1"})
    gh = FakeGitHub(
        check_runs=[
            {"id": 9, "name": "CI", "head_sha": HEAD_SHA},
            {"id": 8, "name": CHECK_NAME, "head_sha": HEAD_SHA},
            {"id": 4, "name": CHECK_NAME, "head_sha": HEAD_SHA},
        ]
    )
    assert upsert_check_run(gh, failing) == "updated"
    name, run_id, conclusion, summary = gh.calls[-1]
    assert (name, run_id, conclusion) == ("update_check_run", 4, "failure")
    assert "<" not in summary and "&lt;b&gt;" in summary
    assert gh.writes() == ["update_check_run"]


def test_o9_b19_publish_makes_its_calls_in_order_and_logs_the_result(tmp_path: Path) -> None:
    gh = FakeGitHub()
    lines: list[str] = []
    assert publish(_artefact(tmp_path), gh, expected_head_sha=HEAD_SHA, log=lines.append) == 0
    assert [call[0] for call in gh.calls] == [
        "get_pull",
        "list_comments",
        "create_comment",
        "list_check_runs",
        "create_check_run",
    ]
    assert gh.comments[0]["body"] == comment_body(sample_report())
    assert len(lines) == 1 and lines[0].startswith("patch-evidence: ")
    assert "comment created" in lines[0] and "check run created" in lines[0]


@pytest.mark.parametrize("moved", ["report", "pull request"])
def test_o9_b19_publish_rejects_a_stale_or_foreign_report(tmp_path: Path, moved: str) -> None:
    newer = "c" * 40
    gh = FakeGitHub(head_sha=newer if moved == "pull request" else HEAD_SHA)
    expected = HEAD_SHA if moved == "pull request" else newer
    lines: list[str] = []
    assert publish(_artefact(tmp_path), gh, expected_head_sha=expected, log=lines.append) == 1
    assert len(lines) == 1 and lines[0].startswith("patch-evidence: rejected:")
    assert "stale or foreign report" in lines[0]
    assert gh.writes() == []


def test_o9_b19_publish_survives_a_github_failure_and_a_rerun_converges(tmp_path: Path) -> None:
    folder = _artefact(tmp_path)
    gh = FakeGitHub()
    gh.fail = "create_check_run"
    gh.fail_message = "boom\n::error::injected " + "x" * 2000
    lines: list[str] = []
    assert publish(folder, gh, expected_head_sha=HEAD_SHA, log=lines.append) == 1
    assert len(lines) == 1 and lines[0].startswith("patch-evidence: github error: 500")
    assert _one_line(lines[0], 500)
    assert len(gh.comments) == 1 and gh.check_runs == []
    # The crash came between the two writes. Running again repairs it without a second comment.
    gh.fail = None
    assert publish(folder, gh, expected_head_sha=HEAD_SHA, log=lines.append) == 0
    assert len(gh.comments) == 1 and len(gh.check_runs) == 1
    assert publish(folder, gh, expected_head_sha=HEAD_SHA, log=lines.append) == 0
    assert len(gh.comments) == 1 and len(gh.check_runs) == 1
    assert "comment updated" in lines[-1] and "check run updated" in lines[-1]


def test_o9_b19_rest_client_sends_the_documented_requests() -> None:
    send = ScriptedSend(
        _ok({"number": 7, "head": {"sha": HEAD_SHA}, "body": "text"}),
        _ok([{"id": 1, "body": "a"}]),
        _ok({"id": 2}, 201),
        _ok({"id": 1}),
        _ok({"number": 7}),
        _ok({"total_count": 1, "check_runs": [{"id": 3, "name": CHECK_NAME}]}),
        _ok({"id": 4}, 201),
        _ok({"id": 3}),
    )
    sleeps: list[float] = []
    gh = RestGitHub("octo/calc", TOKEN, send=send, sleep=sleeps.append)
    assert gh.get_pull(7)["head"] == {"sha": HEAD_SHA}
    assert [c["id"] for c in gh.list_comments(7)] == [1]
    gh.create_comment(7, "new")
    gh.update_comment(1, "edited")
    gh.update_pull_body(7, "description")
    assert [r["id"] for r in gh.list_check_runs(HEAD_SHA)] == [3]
    gh.create_check_run(HEAD_SHA, "neutral", "summary one")
    gh.update_check_run(3, "failure", "summary two")
    assert send.answers == [] and sleeps == []
    root = "/repos/octo/calc"
    assert [(method, urlsplit(url).path) for method, url, _, _ in send.requests] == [
        ("GET", f"{root}/pulls/7"),
        ("GET", f"{root}/issues/7/comments"),
        ("POST", f"{root}/issues/7/comments"),
        ("PATCH", f"{root}/issues/comments/1"),
        ("PATCH", f"{root}/pulls/7"),
        ("GET", f"{root}/commits/{HEAD_SHA}/check-runs"),
        ("POST", f"{root}/check-runs"),
        ("PATCH", f"{root}/check-runs/3"),
    ]
    assert send.requests[0][1] == f"https://api.github.com{root}/pulls/7"
    assert urlsplit(send.requests[1][1]).query == "per_page=100&page=1"
    bodies = [None if body is None else json.loads(body) for _, _, body, _ in send.requests]
    assert bodies[:5] == [None, None, {"body": "new"}, {"body": "edited"}, {"body": "description"}]
    assert bodies[5] is None
    assert bodies[6] == {
        "name": CHECK_NAME,
        "head_sha": HEAD_SHA,
        "status": "completed",
        "conclusion": "neutral",
        "output": {"title": CHECK_NAME, "summary": "summary one"},
    }
    assert bodies[7] == {
        "status": "completed",
        "conclusion": "failure",
        "output": {"title": CHECK_NAME, "summary": "summary two"},
    }
    for _, _, _, headers in send.requests:
        sent = {key.lower(): value for key, value in headers.items()}
        assert sent["authorization"] == f"Bearer {TOKEN}"
        assert sent["accept"] == "application/vnd.github+json"


def test_o9_b19_rest_client_pages_through_comments_up_to_the_cap() -> None:
    def page(start: int, count: int) -> tuple[int, Mapping[str, str], bytes]:
        return _ok([{"id": start + i, "body": "x"} for i in range(count)])

    send = ScriptedSend(page(0, 100), page(100, 3))
    comments = RestGitHub("octo/calc", TOKEN, send=send, sleep=lambda _: None).list_comments(7)
    assert [c["id"] for c in comments] == list(range(103))
    assert [urlsplit(url).query for _, url, _, _ in send.requests] == [
        "per_page=100&page=1",
        "per_page=100&page=2",
    ]
    endless = ScriptedSend(*[page(100 * k, 100) for k in range(MAX_COMMENT_PAGES + 5)])
    comments = RestGitHub("octo/calc", TOKEN, send=endless, sleep=lambda _: None).list_comments(7)
    assert len(endless.requests) == MAX_COMMENT_PAGES
    assert len(comments) == 100 * MAX_COMMENT_PAGES


@pytest.mark.parametrize(
    ("status", "headers", "waited"),
    [
        (429, {"Retry-After": "7"}, 7),
        (403, {"retry-after": "3600"}, 60),
        (403, {"Retry-After": "0"}, 0),
        (429, {}, 1),
        (403, {"Retry-After": "soon"}, 1),
        (429, {"Retry-After": "-5"}, 1),
    ],
)
def test_o9_b19_rest_client_waits_and_retries_once_when_limited(
    status: int, headers: Mapping[str, str], waited: int
) -> None:
    send = ScriptedSend((status, headers, b"{}"), _ok({"number": 7}))
    sleeps: list[float] = []
    gh = RestGitHub("octo/calc", TOKEN, send=send, sleep=sleeps.append)
    assert gh.get_pull(7) == {"number": 7}
    assert sleeps == [waited]
    assert len(send.requests) == 2 and send.requests[0] == send.requests[1]
    # A write is retried the same way: a limited request was not carried out.
    send = ScriptedSend((status, headers, b"{}"), _ok({"id": 2}, 201))
    RestGitHub("octo/calc", TOKEN, send=send, sleep=sleeps.append).create_comment(7, "body")
    assert len(send.requests) == 2 and send.requests[0] == send.requests[1]


def test_o9_b19_rest_client_gives_up_after_one_retry() -> None:
    limited = (429, {"Retry-After": "2"}, b"{}")
    send = ScriptedSend(limited, limited, _ok({"number": 7}))
    sleeps: list[float] = []
    gh = RestGitHub("octo/calc", TOKEN, send=send, sleep=sleeps.append)
    with pytest.raises(GitHubError) as refused:
        gh.get_pull(7)
    assert refused.value.status == 429
    assert len(send.requests) == 2 and sleeps == [2]


@pytest.mark.parametrize("status", [400, 401, 404, 422, 500, 503])
def test_o9_b19_rest_client_errors_carry_the_status_and_never_the_token(status: int) -> None:
    echo = json.dumps({"message": f"Bad credentials {TOKEN}\nsecond line"}).encode("utf-8")
    send = ScriptedSend((status, {}, echo))
    sleeps: list[float] = []
    gh = RestGitHub("octo/calc", TOKEN, send=send, sleep=sleeps.append)
    with pytest.raises(GitHubError) as failed:
        gh.create_comment(7, "body")
    assert failed.value.status == status
    assert TOKEN not in str(failed.value) and "\n" not in str(failed.value)
    assert len(send.requests) == 1 and sleeps == []
    # The network itself failing is status 0, with no retry.
    send = ScriptedSend(OSError(f"connection reset after sending {TOKEN}"))
    with pytest.raises(GitHubError) as broken:
        RestGitHub("octo/calc", TOKEN, send=send, sleep=sleeps.append).get_pull(7)
    assert broken.value.status == 0 and TOKEN not in str(broken.value)
    assert len(send.requests) == 1 and sleeps == []
    # An answer that is not the JSON it should be is an error too, never a crash.
    for payload in (b"<html>busy</html>", b"[1, 2]"):
        send = ScriptedSend((200, {}, payload))
        with pytest.raises(GitHubError):
            RestGitHub("octo/calc", TOKEN, send=send, sleep=sleeps.append).get_pull(7)


@pytest.mark.parametrize(
    "repo",
    [
        "",
        "octo",
        "octo/",
        "/calc",
        "octo/calc/extra",
        "octo/ca lc",
        "../calc",
        "octo/..",
        "o/c?x=1",
    ],
)
def test_o9_b19_rest_client_refuses_a_bad_repository_name(repo: str) -> None:
    send = ScriptedSend()
    with pytest.raises(ValueError):
        RestGitHub(repo, TOKEN, send=send, sleep=lambda _: None)
    assert send.requests == []


def test_o9_b19_rest_client_refuses_an_unsafe_token_or_api_url() -> None:
    for token in ("", "two words", "line\nX-Injected: 1", "tab\tbed", "ghs_\r"):
        with pytest.raises(ValueError) as refused:
            RestGitHub("octo/calc", token, send=ScriptedSend())
        assert not token or token not in str(refused.value)
    for api_url in ("", "api.github.com", "http://api.github.com", "ftp://api.github.com"):
        with pytest.raises(ValueError):
            RestGitHub("octo/calc", TOKEN, api_url=api_url, send=ScriptedSend())
    send = ScriptedSend(_ok({"number": 7}))
    enterprise = RestGitHub(
        "octo/calc", TOKEN, api_url="https://ghe.example.invalid/api/v3/", send=send
    )
    enterprise.get_pull(7)
    assert send.requests[0][1] == "https://ghe.example.invalid/api/v3/repos/octo/calc/pulls/7"


@pytest.mark.parametrize(
    ("argv", "token"),
    [
        ([], "t0ken"),
        (["--artifact-dir", "a", "--repo", "octo/calc"], "t0ken"),
        (
            ["--artifact-dir", "a", "--repo", "octo/calc", "--head-sha", HEAD_SHA, "--bogus"],
            "t0ken",
        ),
        (["--artifact-dir", "a", "--repo", "octo/calc", "--head-sha", "main"], "t0ken"),
        (["--artifact-dir", "a", "--repo", "octo/calc", "--head-sha", "B" * 40], "t0ken"),
        (["--artifact-dir", "a", "--repo", "not a repo", "--head-sha", HEAD_SHA], "t0ken"),
        (["--artifact-dir", "a", "--repo", "octo/calc", "--head-sha", HEAD_SHA], None),
        (["--artifact-dir", "a", "--repo", "octo/calc", "--head-sha", HEAD_SHA], ""),
    ],
)
def test_o9_b19_main_returns_2_for_bad_arguments_or_no_token(
    argv: list[str],
    token: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    if token is not None:
        monkeypatch.setenv("GITHUB_TOKEN", token)
    assert comment.main(argv) == 2
    captured = capsys.readouterr()
    assert captured.err.strip(), "exit 2 must say why on standard error"
    assert "t0ken" not in captured.err + captured.out


def test_o9_b19_module_runs_as_a_script() -> None:
    env = {key: value for key, value in os.environ.items() if key != "GITHUB_TOKEN"}
    done = subprocess.run(
        [sys.executable, "-m", "patch_evidence.comment"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 2
    assert done.stderr.strip()
