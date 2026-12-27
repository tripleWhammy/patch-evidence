"""Git plumbing: resolve refs, find the merge base, list changed files, make worktrees."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path


class GitError(Exception):
    """A git command failed; the message is git's own."""


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        raise GitError(proc.stderr.strip() or f"git {' '.join(args)} failed")
    return proc.stdout


def resolve(repo: Path, ref: str) -> str:
    """The full commit sha ``ref`` names."""
    return git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()


def merge_base(repo: Path, base: str, head: str) -> str:
    return git(repo, "merge-base", base, head).strip()


def changed_files(repo: Path, base_sha: str, head_sha: str) -> list[tuple[str, str]]:
    """``(status, path)`` for each file that differs, renames shown as a delete and an add."""
    out = git(repo, "diff", "--name-status", "--no-renames", "-z", base_sha, head_sha)
    parts = [p for p in out.split("\0") if p]
    return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]


_SLUG = re.compile(r"[:/]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")


def repo_slug(repo: Path) -> str:
    """``owner/name`` from the origin remote, else ``local/<folder name>``."""
    try:
        match = _SLUG.search(git(repo, "remote", "get-url", "origin").strip())
    except GitError:
        match = None
    if match is not None:
        return f"{match.group(1)}/{match.group(2)}"
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", repo.resolve().name) or "repo"
    return f"local/{name}"


_TMP_PREFIX = "patch-evidence-"
_TREE = "tree"
_OWN_FOLDER = re.compile(re.escape(_TMP_PREFIX) + r"[a-z0-9_]{8}")  # as tempfile names it


@contextmanager
def worktree(repo: Path, sha: str) -> Generator[Path]:
    """A detached checkout of ``sha`` in a temporary folder, removed afterwards."""
    with tempfile.TemporaryDirectory(prefix=_TMP_PREFIX) as tmp:
        path = Path(tmp) / _TREE
        prune(repo)
        git(repo, "worktree", "add", "--detach", "--quiet", str(path), sha)
        try:
            yield path
        finally:
            try:
                _forget(repo, path)
            except GitError:
                # Git refuses a checkout whose .git file is gone or damaged, but not a missing one.
                shutil.rmtree(path, ignore_errors=True)
                with suppress(GitError):
                    _forget(repo, path)


@dataclass(frozen=True)
class Hunk:
    """A changed range on the head side: ``count`` lines from line ``start`` (1-based).

    ``count`` is 0 for a pure deletion, which sits after head line ``start`` (0 = top of file).
    """

    start: int
    count: int


_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SIMPLE_ESCAPES = {
    "a": 7,
    "b": 8,
    "f": 12,
    "n": 10,
    "r": 13,
    "t": 9,
    "v": 11,
    "\\": 92,
    '"': 34,
}
_OCTAL = "01234567"


def _unquote_c(inner: str) -> str:
    """Undo git's C-style quoting of a path (the text between the double quotes)."""
    out = bytearray()
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch != "\\" or i + 1 >= n:
            out += ch.encode("utf-8", errors="replace")
            i += 1
            continue
        nxt = inner[i + 1]
        if nxt in _OCTAL:
            j = i + 1
            while j < n and j < i + 4 and inner[j] in _OCTAL:
                j += 1
            out.append(int(inner[i + 1 : j], 8) & 0xFF)
            i = j
        elif nxt in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[nxt])
            i += 2
        else:
            out += nxt.encode("utf-8", errors="replace")
            i += 2
    return out.decode("utf-8", errors="replace")


def _head_path(line: str) -> str | None:
    """The head path of a ``+++ `` line, or ``None`` for ``/dev/null`` and odd lines."""
    rest = line[4:].removesuffix("\t")
    if len(rest) >= 2 and rest.startswith('"') and rest.endswith('"'):
        rest = _unquote_c(rest[1:-1])
    if not rest.startswith("b/"):
        return None
    return rest[2:]


def parse_unified_diff(text: str) -> dict[str, list[Hunk]]:
    result: dict[str, list[Hunk]] = {}
    lines = text.split("\n")
    total = len(lines)
    current: str | None = None
    i = 0
    while i < total:
        line = lines[i]
        i += 1
        if line.startswith("@@ "):
            match = _HUNK_HEADER.match(line)
            if match is None:
                continue
            removed = 1 if match.group(2) is None else int(match.group(2))
            start = int(match.group(3))
            added = 1 if match.group(4) is None else int(match.group(4))
            if current is not None:
                result.setdefault(current, []).append(Hunk(start, added))
            # The body is exactly the announced lines, whatever they hold.
            while i < total:
                body = lines[i]
                if body.startswith("\\"):
                    i += 1
                elif removed > 0 and body.startswith("-"):
                    removed -= 1
                    i += 1
                elif added > 0 and body.startswith("+"):
                    added -= 1
                    i += 1
                else:
                    break
        elif line.startswith(("diff --git ", "--- ")):
            current = None
        elif line.startswith("+++ "):
            current = _head_path(line)
    return result


def _git_bytes(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(message or f"git {' '.join(args)} failed")
    return proc.stdout


def diff_hunks(repo: Path, base_sha: str, head_sha: str) -> dict[str, list[Hunk]]:
    changes = changed_files(repo, base_sha, head_sha)
    wanted = {path for status, path in changes if status in ("A", "M")}
    raw = _git_bytes(
        repo,
        "diff",
        "-U0",
        "--no-renames",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--text",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base_sha,
        head_sha,
    )
    parsed = parse_unified_diff(raw.decode("utf-8", errors="replace"))
    return {path: hunks for path, hunks in parsed.items() if path in wanted}


def changed_lines(hunks: Sequence[Hunk]) -> frozenset[int]:
    lines: set[int] = set()
    for hunk in hunks:
        if hunk.count > 0:
            lines.update(range(hunk.start, hunk.start + hunk.count))
    return frozenset(lines)


def read_at(repo: Path, sha: str, path: str) -> str | None:
    commit = resolve(repo, sha)
    if not path:
        return None
    probe = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{commit}:{path}"],
        capture_output=True,
        text=True,
        check=False,
    )
    oid = probe.stdout.strip()
    if probe.returncode != 0 or not oid:
        return None
    kind = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-t", oid],
        capture_output=True,
        text=True,
        check=False,
    )
    if kind.returncode != 0 or kind.stdout.strip() != "blob":
        return None
    return _git_bytes(repo, "cat-file", "blob", oid).decode("utf-8", errors="replace")


def _forget(repo: Path, path: Path) -> None:
    # Forced twice: a run killed during `git worktree add` leaves its entry locked.
    git(repo, "worktree", "remove", "--force", "--force", str(path))


def prune(repo: Path) -> None:
    """Forget the worktrees that killed runs of this tool left behind, and no others.

    Not `git worktree prune`: that drops every entry whose folder is missing, such as one on an
    unmounted disk, and can delete an entry that another process is still creating.
    """
    for line in _git_bytes(repo, "worktree", "list", "--porcelain").split(b"\n"):
        if not line.startswith(b"worktree "):
            continue
        path = Path(os.fsdecode(line.removeprefix(b"worktree ")))
        if path.name != _TREE or _OWN_FOLDER.fullmatch(path.parent.name) is None:
            continue
        # A live run makes the temporary folder before the entry, so a missing one means it ended.
        if not path.parent.exists():
            with suppress(GitError):  # another run may have removed it first
                _forget(repo, path)
