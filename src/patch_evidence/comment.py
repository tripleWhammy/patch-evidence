"""The trusted side: validate an analysis artefact, then upsert one comment and one check run.

Run as `python -m patch_evidence.comment`. It never checks out or runs pull-request code.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import IO, Literal, NoReturn, Protocol, cast

from patch_evidence.report import render_md, schema
from patch_evidence.report.digest import report_digest

EVIDENCE_NAME = "evidence.json"
PR_NUMBER_NAME = "pr_number"
CHECK_NAME = "Patch Evidence"
MAX_ARTEFACT_BYTES = 1_000_000
MAX_COMMENT_PAGES = 10

Log = Callable[[str], None]
Send = Callable[[str, str, bytes | None, Mapping[str, str]], tuple[int, Mapping[str, str], bytes]]
"""One HTTP request: ``(method, url, body, headers) -> (status, response headers, body)``."""


class ArtefactError(Exception):
    """The artefact is rejected; the message is the log line."""


class GitHubError(Exception):
    """A GitHub API call failed. ``status`` is the HTTP status, or 0 for a network error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class GitHub(Protocol):
    def get_pull(self, number: int) -> Mapping[str, object]: ...

    def list_comments(self, number: int) -> Sequence[Mapping[str, object]]: ...

    def create_comment(self, number: int, body: str) -> None: ...

    def update_comment(self, comment_id: int, body: str) -> None: ...

    def update_pull_body(self, number: int, body: str) -> None: ...

    def list_check_runs(self, head_sha: str) -> Sequence[Mapping[str, object]]: ...

    def create_check_run(self, head_sha: str, conclusion: str, summary: str) -> None: ...

    def update_check_run(self, check_run_id: int, conclusion: str, summary: str) -> None: ...


@dataclass(frozen=True)
class Artefact:
    report: dict[str, object]
    pr: int


_MAX_MESSAGE = 300
_MAX_LOG = 500
_MAX_COMMENT_CHARS = 65_536
_MAX_URL = 2_000
_MAX_API_MESSAGE = 200
_MAX_RESPONSE_BYTES = 32_000_000
_MAX_RETRY_AFTER = 60
_PAGE_SIZE = 100
_URL = re.compile(r"https://[A-Za-z0-9._~:/?#&=%+@-]+")
_PR_NUMBER = re.compile(rb"[1-9][0-9]{0,9}")
_REPO_PART = re.compile(r"[A-Za-z0-9_.-]+")
_SHA = re.compile(r"[0-9a-f]{40}")
_RETRY_AFTER = re.compile(r"[0-9]+")


def _one_line(text: str, limit: int) -> str:
    """``text`` on one line: control and other unprintable characters become spaces, then cut."""
    flat = "".join(char if char.isprintable() else " " for char in text)
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _reject(message: str) -> NoReturn:
    raise ArtefactError(_one_line(message, _MAX_MESSAGE))


def _read_file(folder: Path, name: str) -> bytes:
    """One regular file of the artefact, at most ``MAX_ARTEFACT_BYTES``; never follows a link."""
    path = folder / name
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        _reject(f"{name} is missing")
    except OSError as exc:
        _reject(f"{name} cannot be read: {type(exc).__name__}")
    if not stat.S_ISREG(info.st_mode):
        _reject(f"{name} is not a regular file")
    if info.st_size > MAX_ARTEFACT_BYTES:
        _reject(f"{name} is too large (over {MAX_ARTEFACT_BYTES} bytes)")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        _reject(f"{name} is missing")
    except OSError as exc:
        # O_NOFOLLOW refuses a link that replaced the file after the lstat.
        _reject(f"{name} is not a regular file or cannot be read: {type(exc).__name__}")
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            _reject(f"{name} is not a regular file")
        chunks: list[bytes] = []
        size = 0
        while size <= MAX_ARTEFACT_BYTES:
            chunk = os.read(fd, MAX_ARTEFACT_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError as exc:
        _reject(f"{name} cannot be read: {type(exc).__name__}")
    finally:
        os.close(fd)
    if size > MAX_ARTEFACT_BYTES:
        _reject(f"{name} is too large (over {MAX_ARTEFACT_BYTES} bytes)")
    return b"".join(chunks)


def _parse_report(data: bytes) -> dict[str, object]:
    invalid = f"{EVIDENCE_NAME} is not valid JSON"
    try:
        parsed: object = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        _reject(invalid)
    if not isinstance(parsed, dict):
        _reject(f"{EVIDENCE_NAME} is not a JSON object")
    report = cast(dict[str, object], parsed)
    try:
        problems = schema.errors(report)
        if problems:
            _reject(f"{EVIDENCE_NAME} does not match the schema: {problems[0]}")
        expected = report_digest(report)
    except (ValueError, RecursionError):
        _reject(invalid)
    if report.get("report_digest") != expected:
        _reject(f"{EVIDENCE_NAME} digest mismatch: report_digest is not the digest of the report")
    return report


def load_artefact(folder: Path) -> Artefact:
    report = _parse_report(_read_file(folder, EVIDENCE_NAME))
    raw = _read_file(folder, PR_NUMBER_NAME)
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    if _PR_NUMBER.fullmatch(raw) is None:
        _reject(f"bad pr_number: {PR_NUMBER_NAME} must hold one number from 1 to 9999999999")
    number = int(raw)
    if report.get("pr") is not None and report.get("pr") != number:
        _reject(f"pr_number does not match the report: the file says {number}")
    return Artefact(report=report, pr=number)


def comment_body(report: Mapping[str, object], json_url: str | None = None) -> str:
    url = None
    if json_url is not None and len(json_url) <= _MAX_URL and _URL.fullmatch(json_url):
        url = json_url
    body = render_md.render(dict(report), json_url=url)
    if len(body) > _MAX_COMMENT_CHARS:
        _reject(f"comment too long: {len(body)} characters, at most {_MAX_COMMENT_CHARS}")
    return body


def _summary(report: Mapping[str, object]) -> Mapping[str, object]:
    summary = report.get("summary")
    return cast(Mapping[str, object], summary) if isinstance(summary, Mapping) else {}


def check_conclusion(report: Mapping[str, object]) -> Literal["neutral", "failure"]:
    return "failure" if _summary(report).get("status") == "fail" else "neutral"


def verify_pull(gh: GitHub, artefact: Artefact, expected_head_sha: str) -> Mapping[str, object]:
    if artefact.report.get("head_sha") != expected_head_sha:
        _reject("stale or foreign report: the report is not for the commit of this run")
    pull = gh.get_pull(artefact.pr)
    head = pull.get("head")
    sha = cast(Mapping[str, object], head).get("sha") if isinstance(head, Mapping) else None
    if sha != expected_head_sha:
        _reject(f"stale or foreign report: pull request {artefact.pr} has another head commit")
    return pull


def _id(item: Mapping[str, object]) -> int | None:
    value = item.get("id")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _by_a_person(comment: Mapping[str, object]) -> bool:
    user = comment.get("user")
    return isinstance(user, Mapping) and cast(Mapping[str, object], user).get("type") == "User"


def upsert_comment(gh: GitHub, pr: int, body: str) -> Literal["created", "updated"]:
    ours: list[int] = []
    for item in gh.list_comments(pr):
        text = item.get("body")
        number = _id(item)
        marked = isinstance(text, str) and text.startswith(render_md.MARKER)
        if marked and number is not None and not _by_a_person(item):
            ours.append(number)
    if not ours:
        gh.create_comment(pr, body)
        return "created"
    gh.update_comment(min(ours), body)
    return "updated"


def upsert_check_run(gh: GitHub, report: Mapping[str, object]) -> Literal["created", "updated"]:
    head_sha = str(report.get("head_sha", ""))
    conclusion = check_conclusion(report)
    summary = render_md.escape(str(_summary(report).get("headline", "")))
    ours = [
        number
        for run in gh.list_check_runs(head_sha)
        if run.get("name") == CHECK_NAME and (number := _id(run)) is not None
    ]
    if not ours:
        gh.create_check_run(head_sha, conclusion, summary)
        return "created"
    gh.update_check_run(min(ours), conclusion, summary)
    return "updated"


def publish(
    folder: Path,
    gh: GitHub,
    *,
    expected_head_sha: str,
    json_url: str | None = None,
    log: Log = print,
) -> int:
    try:
        artefact = load_artefact(folder)
        verify_pull(gh, artefact, expected_head_sha)
        body = comment_body(artefact.report, json_url)
        comment = upsert_comment(gh, artefact.pr, body)
        check_run = upsert_check_run(gh, artefact.report)
    except ArtefactError as exc:
        log(_one_line(f"patch-evidence: rejected: {exc}", _MAX_LOG))
        return 1
    except GitHubError as exc:
        log(_one_line(f"patch-evidence: github error: {exc.status} {exc}", _MAX_LOG))
        return 1
    log(f"patch-evidence: comment {comment}, check run {check_run}")
    return 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is answered as it is: the token never follows it to another address."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _urllib_send(
    method: str, url: str, body: bytes | None, headers: Mapping[str, str]
) -> tuple[int, Mapping[str, str], bytes]:
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with opener.open(request, timeout=30) as response:
            answer = cast(bytes, response.read(_MAX_RESPONSE_BYTES))
            return int(response.status), dict(response.headers.items()), answer
    except urllib.error.HTTPError as error:
        answer = error.read(_MAX_RESPONSE_BYTES)
        return int(error.code), dict(error.headers.items()), answer


def _retry_after(headers: Mapping[str, str]) -> int:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            text = value.strip()
            if _RETRY_AFTER.fullmatch(text) is None:
                return 1
            return _MAX_RETRY_AFTER if len(text) > 4 else min(int(text), _MAX_RETRY_AFTER)
    return 1


class RestGitHub:
    """The GitHub REST client the action uses; ``send`` is the one place that touches the network."""

    def __init__(
        self,
        repo: str,
        token: str,
        *,
        api_url: str = "https://api.github.com",
        send: Send | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        parts = repo.split("/")
        if len(parts) != 2 or any(
            _REPO_PART.fullmatch(part) is None or part in (".", "..") for part in parts
        ):
            raise ValueError("the repository must be owner/name")
        if not token or any(char.isspace() or not char.isprintable() for char in token):
            raise ValueError("the token is empty or holds whitespace or a control character")
        if not api_url.startswith("https://") or any(
            char.isspace() or not char.isprintable() for char in api_url
        ):
            raise ValueError("the API URL must start with https://")
        api_url = api_url.removesuffix("/")
        self._root = f"{api_url}/repos/{repo}"
        self._path_root = f"/repos/{repo}"
        self._token = token
        self._send: Send = send if send is not None else _urllib_send
        self._sleep: Callable[[float], None] = sleep if sleep is not None else time.sleep

    def _clean(self, text: str, limit: int) -> str:
        return _one_line(text.replace(self._token, "***"), limit)

    def _error(self, status: int, where: str, detail: str = "") -> GitHubError:
        message = f"{where}: HTTP {status}"
        if detail:
            message += " " + self._clean(detail, _MAX_API_MESSAGE)
        return GitHubError(status, self._clean(message, _MAX_LOG))

    def _request(self, method: str, path: str, payload: object = None) -> object:
        url = self._root + path
        where = f"{method} {self._path_root}{path}"
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "patch-evidence",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            status, answer_headers, answer = self._send(method, url, body, headers)
            if status in (403, 429):
                self._sleep(_retry_after(answer_headers))
                status, answer_headers, answer = self._send(method, url, body, headers)
        except OSError as exc:
            detail = f"network error: {type(exc).__name__} {exc}"
            raise GitHubError(0, self._clean(f"{where}: {detail}", _MAX_LOG)) from None
        try:
            parsed: object = json.loads(answer.decode("utf-8"))
        except (ValueError, RecursionError):
            parsed = None
        if not 200 <= status < 300:
            detail = ""
            if isinstance(parsed, dict):
                found = cast(dict[str, object], parsed).get("message")
                detail = found if isinstance(found, str) else ""
            raise self._error(status, where, detail)
        if not isinstance(parsed, (dict, list)):
            raise self._error(status, where, "the answer is not JSON")
        return cast(object, parsed)

    def _object(self, method: str, path: str, payload: object = None) -> dict[str, object]:
        answer = self._request(method, path, payload)
        if not isinstance(answer, dict):
            raise self._error(200, f"{method} {self._path_root}{path}", "expected a JSON object")
        return cast(dict[str, object], answer)

    def _objects(self, value: object, where: str) -> list[Mapping[str, object]]:
        if not isinstance(value, list):
            raise self._error(200, where, "expected a JSON list")
        items = cast(list[object], value)
        if not all(isinstance(item, dict) for item in items):
            raise self._error(200, where, "expected a list of JSON objects")
        return [cast(Mapping[str, object], item) for item in items]

    def get_pull(self, number: int) -> Mapping[str, object]:
        return self._object("GET", f"/pulls/{number}")

    def list_comments(self, number: int) -> Sequence[Mapping[str, object]]:
        comments: list[Mapping[str, object]] = []
        for page in range(1, MAX_COMMENT_PAGES + 1):
            path = f"/issues/{number}/comments?per_page={_PAGE_SIZE}&page={page}"
            found = self._objects(self._request("GET", path), f"GET {self._path_root}{path}")
            comments.extend(found)
            if len(found) < _PAGE_SIZE:
                break
        return comments

    def create_comment(self, number: int, body: str) -> None:
        self._object("POST", f"/issues/{number}/comments", {"body": body})

    def update_comment(self, comment_id: int, body: str) -> None:
        self._object("PATCH", f"/issues/comments/{comment_id}", {"body": body})

    def update_pull_body(self, number: int, body: str) -> None:
        self._object("PATCH", f"/pulls/{number}", {"body": body})

    def list_check_runs(self, head_sha: str) -> Sequence[Mapping[str, object]]:
        path = f"/commits/{head_sha}/check-runs"
        answer = self._object("GET", path)
        return self._objects(answer.get("check_runs"), f"GET {self._path_root}{path}")

    def create_check_run(self, head_sha: str, conclusion: str, summary: str) -> None:
        payload = {
            "name": CHECK_NAME,
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": CHECK_NAME, "summary": summary},
        }
        self._object("POST", "/check-runs", payload)

    def update_check_run(self, check_run_id: int, conclusion: str, summary: str) -> None:
        payload = {
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": CHECK_NAME, "summary": summary},
        }
        self._object("PATCH", f"/check-runs/{check_run_id}", payload)


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


def _usage(message: str) -> int:
    print(f"patch-evidence comment: {_one_line(message, _MAX_LOG)}", file=sys.stderr)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Parser(
        prog="python -m patch_evidence.comment",
        description="Validate an analysis artefact and upsert the pull request comment.",
        add_help=False,
    )
    parser.add_argument("--artifact-dir", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--json-url", default=None)
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except _UsageError as exc:
        return _usage(str(exc))
    head_sha = cast(str, args.head_sha)
    if _SHA.fullmatch(head_sha) is None:
        return _usage("--head-sha must be 40 lower-case hexadecimal characters")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        return _usage("GITHUB_TOKEN is not set")
    api_url = os.environ.get("GITHUB_API_URL") or "https://api.github.com"
    try:
        gh = RestGitHub(cast(str, args.repo), token, api_url=api_url)
    except ValueError as exc:
        return _usage(str(exc))
    return publish(
        Path(cast(str, args.artifact_dir)),
        gh,
        expected_head_sha=head_sha,
        json_url=cast("str | None", args.json_url),
    )


if __name__ == "__main__":
    sys.exit(main())
