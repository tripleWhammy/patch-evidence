"""`publish: description`: keep the report in one marked section of the pull request description.

Run as `python -m patch_evidence.description`.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn, cast

from patch_evidence import comment
from patch_evidence.comment import ArtefactError, GitHub, GitHubError, Log, RestGitHub

START = "<!-- patch-evidence:start -->"
END = "<!-- patch-evidence:end -->"
MAX_BODY_CHARS = 65_536

_MAX_LOG = 500
_SHA = re.compile(r"[0-9a-f]{40}")


class MarkerError(Exception):
    """The description cannot be edited safely; the message says why."""


def _one_line(text: str, limit: int = _MAX_LOG) -> str:
    """``text`` on one line: unprintable characters become spaces, then it is cut to ``limit``."""
    flat = "".join(char if char.isprintable() else " " for char in text)
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def replace_section(body: str, section: str) -> str:
    starts = body.count(START)
    ends = body.count(END)
    if starts == 0 and ends == 0:
        raise MarkerError("no markers: the description holds no patch-evidence marker pair")
    if starts == 0:
        raise MarkerError("missing start marker: the description holds no start marker")
    if ends == 0:
        raise MarkerError("missing end marker: the description holds no end marker")
    if starts > 1 or ends > 1:
        raise MarkerError("repeated marker: the description holds a marker more than once")
    start_at = body.index(START)
    end_at = body.index(END)
    if end_at < start_at:
        raise MarkerError("markers reversed: the end marker stands before the start marker")
    if START in section or END in section:
        raise MarkerError("section contains a marker: the report would break the marker pair")
    head = body[: start_at + len(START)]
    tail = body[end_at:]
    result = head + "\n" + section.strip("\n") + "\n" + tail
    if len(result) > MAX_BODY_CHARS:
        raise MarkerError(
            f"description too long: {len(result)} characters, at most {MAX_BODY_CHARS}"
        )
    return result


def publish(
    folder: Path,
    gh: GitHub,
    *,
    expected_head_sha: str,
    json_url: str | None = None,
    log: Log = print,
) -> int:
    try:
        artefact = comment.load_artefact(folder)
        pull = comment.verify_pull(gh, artefact, expected_head_sha)
        found = pull.get("body")
        current = found if isinstance(found, str) else ""
        full = comment.comment_body(artefact.report, json_url)
        section = full.partition("\n")[2]
        try:
            text = replace_section(current, section)
        except MarkerError as exc:
            log(_one_line(f"patch-evidence: description left unchanged: {exc}"))
            outcome = comment.upsert_comment(gh, artefact.pr, full)
            log(f"patch-evidence: comment {outcome}")
        else:
            if text != current:
                gh.update_pull_body(artefact.pr, text)
                log("patch-evidence: description updated")
            else:
                log("patch-evidence: description already up to date")
        check_run = comment.upsert_check_run(gh, artefact.report)
    except ArtefactError as exc:
        log(_one_line(f"patch-evidence: rejected: {exc}"))
        return 1
    except GitHubError as exc:
        log(_one_line(f"patch-evidence: github error: {exc.status} {exc}"))
        return 1
    log(f"patch-evidence: check run {check_run}")
    return 0


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


def _usage(message: str) -> int:
    print(f"patch-evidence description: {_one_line(message)}", file=sys.stderr)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Parser(
        prog="python -m patch_evidence.description",
        description="Validate an analysis artefact and update the pull request description.",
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
