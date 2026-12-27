"""Bead B06, diff hunks and file reads in `workspace`."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest

from patch_evidence.workspace import (
    GitError,
    Hunk,
    changed_files,
    changed_lines,
    diff_hunks,
    parse_unified_diff,
    prune,
    read_at,
    worktree,
)
from tests.o9_support import git, make_repo, sha

TEN_LINES = "a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n"
TEN_LINES_CHANGED = "a\nB\nc\nd\ne\nf\ng\nh\nI\nI2\nj\n"

MODIFIED = """\
diff --git a/mod.py b/mod.py
index 92dfa21..a79278f 100644
--- a/mod.py
+++ b/mod.py
@@ -2 +2 @@ a
-b
+B
@@ -9 +9,2 @@ h
-i
+I
+I2
"""

SEVERAL_FILES = """\
diff --git a/added.py b/added.py
new file mode 100644
index 0000000..5804e55
--- /dev/null
+++ b/added.py
@@ -0,0 +1,3 @@
+n1
+n2
+n3
diff --git a/bin.dat b/bin.dat
index bdc955b..8835708 100644
Binary files a/bin.dat and b/bin.dat differ
diff --git a/empty_new.py b/empty_new.py
new file mode 100644
index 0000000..e69de29
diff --git a/gone.py b/gone.py
deleted file mode 100644
index 04ec35a..0000000
--- a/gone.py
+++ /dev/null
@@ -1,3 +0,0 @@
-x
-y
-z
diff --git a/mode.py b/mode.py
old mode 100644
new mode 100755
diff --git a/new_name.py b/new_name.py
new file mode 100644
index 0000000..4286f42
--- /dev/null
+++ b/new_name.py
@@ -0,0 +1 @@
+r
diff --git a/old_name.py b/old_name.py
deleted file mode 100644
index 4286f42..0000000
--- a/old_name.py
+++ /dev/null
@@ -1 +0,0 @@
-r
"""

DELETIONS = """\
diff --git a/mid.py b/mid.py
index f384549..a9c7698 100644
--- a/mid.py
+++ b/mid.py
@@ -2,2 +1,0 @@ one
-two
-three
diff --git a/top.py b/top.py
index 4cb29ea..1946f04 100644
--- a/top.py
+++ b/top.py
@@ -1 +0,0 @@
-one
"""

ODD_PATHS = (
    'diff --git "a/caf\\303\\251.py" "b/caf\\303\\251.py"\n'
    "index 3367afd..3e75765 100644\n"
    '--- "a/caf\\303\\251.py"\n'
    '+++ "b/caf\\303\\251.py"\n'
    "@@ -1 +1 @@\n-old\n+new\n"
    "diff --git a/my file.py b/my file.py\n"
    "index 3367afd..3e75765 100644\n"
    "--- a/my file.py\t\n"
    "+++ b/my file.py\t\n"
    "@@ -1 +1,2 @@\n-old\n+new\n+newer\n"
    "diff --git a/a b/c.py b/a b/c.py\n"
    "index 3367afd..3e75765 100644\n"
    "--- a/a b/c.py\t\n"
    "+++ b/a b/c.py\t\n"
    "@@ -3 +3 @@\n-old\n+new\n"
    'diff --git "a/q\\"uo\\\\te\\tx.py" "b/q\\"uo\\\\te\\tx.py"\n'
    "index b68fde2..1611241 100644\n"
    '--- "a/q\\"uo\\\\te\\tx.py"\n'
    '+++ "b/q\\"uo\\\\te\\tx.py"\n'
    "@@ -4,0 +5 @@\n+k2\n"
)

NO_NEWLINE_AND_CRLF = (
    "diff --git a/crlf.py b/crlf.py\n"
    "index c30dea8..57213eb 100644\n"
    "--- a/crlf.py\n"
    "+++ b/crlf.py\n"
    "@@ -2 +2 @@ a\n"
    "-b\r\n"
    "+B\r\n"
    "@@ -7,0 +8,2 @@\n"
    "+c\r\n"
    "+d\r\n"
    "diff --git a/noeol.py b/noeol.py\n"
    "index 0a207c0..817f660 100644\n"
    "--- a/noeol.py\n"
    "+++ b/noeol.py\n"
    "@@ -2 +2 @@ a\n"
    "-b\n"
    "\\ No newline at end of file\n"
    "+c\n"
    "\\ No newline at end of file\n"
    "diff --git a/after.py b/after.py\n"
    "index 0a207c0..817f660 100644\n"
    "--- a/after.py\n"
    "+++ b/after.py\n"
    "@@ -5 +5 @@\n"
    "-b\n"
    "+c\n"
)

# What git prints when a pull request removes the line "-- a/fake.py" and adds "++ b/evil.py".
BODY_LOOKS_LIKE_HEADERS = """\
diff --git a/fake.py b/fake.py
index b445c34..8639c74 100644
--- a/fake.py
+++ b/fake.py
@@ -2 +2 @@ keep
--- a/fake.py
+++ b/evil.py
@@ -4 +4 @@ filler
-old
+new
"""


def _commit_bytes(root: Path, base: Mapping[str, bytes], head: Mapping[str, bytes]) -> Path:
    """Like `make_repo`, for content that is not text: ``base`` on `main`, ``head`` on `pr`."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    for name, data in base.items():
        (repo / name).write_bytes(data)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "pr")
    for name, data in head.items():
        (repo / name).write_bytes(data)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return repo


def test_o9_b06_a_modified_file_gives_one_hunk_per_changed_run() -> None:
    assert parse_unified_diff(MODIFIED) == {"mod.py": [Hunk(2, 1), Hunk(9, 2)]}


def test_o9_b06_added_files_are_one_hunk_and_files_without_head_lines_are_absent() -> None:
    hunks = parse_unified_diff(SEVERAL_FILES)

    # Deleted, binary, mode-only and empty added files are absent; a rename is a delete and an add.
    assert hunks == {"added.py": [Hunk(1, 3)], "new_name.py": [Hunk(1, 1)]}


def test_o9_b06_a_pure_deletion_is_a_hunk_of_no_lines_after_the_line_before_it() -> None:
    assert parse_unified_diff(DELETIONS) == {"mid.py": [Hunk(1, 0)], "top.py": [Hunk(0, 0)]}


def test_o9_b06_quoted_and_spaced_paths_come_out_as_plain_text() -> None:
    assert parse_unified_diff(ODD_PATHS) == {
        "café.py": [Hunk(1, 1)],
        "my file.py": [Hunk(1, 2)],
        "a b/c.py": [Hunk(3, 1)],
        'q"uo\\te\tx.py': [Hunk(5, 1)],
    }


def test_o9_b06_crlf_content_and_the_no_newline_marker_do_not_disturb_the_count() -> None:
    assert parse_unified_diff(NO_NEWLINE_AND_CRLF) == {
        "crlf.py": [Hunk(2, 1), Hunk(8, 2)],
        "noeol.py": [Hunk(2, 1)],
        "after.py": [Hunk(5, 1)],
    }


def test_o9_b06_a_hunk_body_line_is_never_read_as_a_file_header() -> None:
    assert parse_unified_diff(BODY_LOOKS_LIKE_HEADERS) == {"fake.py": [Hunk(2, 1), Hunk(4, 1)]}


def test_o9_b06_lines_are_split_on_newline_only() -> None:
    # One added line holds a form feed, a carriage return and a line separator, each followed by
    # text that would be a header if the parser broke the line there.
    text = (
        "diff --git a/a.py b/a.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/a.py\n"
        "+++ b/a.py\n"
        "@@ -1 +1 @@\n"
        "-x = 1\n"
        "+x = 2\x0c+++ b/evil.py\r@@ -1 +1,50 @@ @@ -9 +9,9 @@\n"
        "@@ -5 +5,2 @@\n"
        "-y\n"
        "+y1\n"
        "+y2\n"
    )

    assert parse_unified_diff(text) == {"a.py": [Hunk(1, 1), Hunk(5, 2)]}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        "hello\nworld\n",
        "@@ -1 +1 @@\n-a\n+b\n",  # a hunk before any file header
        "+++ b/x.py\n",
        "--- a/x.py\n+++ b/x.py\n",
        "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ nonsense @@\n",
        "diff --git a/x.py b/x.py\n--- a/x.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-a\n-b\n",
        '+++ "b/unterminated\\\n',
        "\x00\x01\x02 binary rubbish \ud800",
        "@@ -1 +1 @@\n" * 2000,
    ],
)
def test_o9_b06_text_that_is_not_a_diff_gives_nothing_and_never_raises(text: str) -> None:
    assert parse_unified_diff(text) == {}


def test_o9_b06_a_diff_cut_off_inside_a_hunk_keeps_the_hunks_already_read() -> None:
    cut = MODIFIED[: MODIFIED.index("+I2")]
    assert cut.endswith("+I\n")

    assert parse_unified_diff(cut) == {"mod.py": [Hunk(2, 1), Hunk(9, 2)]}
    assert parse_unified_diff(MODIFIED.rstrip("\n")) == {"mod.py": [Hunk(2, 1), Hunk(9, 2)]}


def test_o9_b06_a_large_added_file_is_one_hunk() -> None:
    body = "".join(f"+line {n}\n" for n in range(5000))
    text = (
        "diff --git a/big.py b/big.py\nnew file mode 100644\nindex 0000000..1111111\n"
        "--- /dev/null\n+++ b/big.py\n@@ -0,0 +1,5000 @@\n" + body + MODIFIED
    )

    assert parse_unified_diff(text) == {
        "big.py": [Hunk(1, 5000)],
        "mod.py": [Hunk(2, 1), Hunk(9, 2)],
    }


def test_o9_b06_changed_lines_are_the_lines_inside_hunks_that_add() -> None:
    assert changed_lines([Hunk(2, 1), Hunk(9, 2), Hunk(20, 0)]) == frozenset({2, 9, 10})
    assert changed_lines([Hunk(0, 0)]) == frozenset()
    assert changed_lines([]) == frozenset()
    assert changed_lines([Hunk(1, 5000)]) == frozenset(range(1, 5001))
    assert isinstance(changed_lines([Hunk(1, 1)]), frozenset)


def test_o9_b06_diff_hunks_of_a_real_repository_cover_every_kind_of_change(
    tmp_path: Path,
) -> None:
    repo = make_repo(
        tmp_path,
        {
            "mod.py": TEN_LINES,
            "gone.py": "x\ny\nz\n",
            "top.py": "one\ntwo\nthree\n",
            "mid.py": "one\ntwo\nthree\nfour\n",
            "my file.py": "old\n",
            "café.py": "old\n",
            "old_name.py": "r\n",
            "noeol.py": "a\nb",
            "crlf.py": "a\r\nb\r\n",
            "same.py": "untouched\n",
            "mode.py": "m\n",
        },
        {
            "mod.py": TEN_LINES_CHANGED,
            "gone.py": None,
            "top.py": "two\nthree\n",
            "mid.py": "one\nfour\n",
            "my file.py": "new\n",
            "café.py": "new\n",
            "old_name.py": None,
            "new_name.py": "r\n",
            "noeol.py": "a\nc",
            "crlf.py": "a\r\nB\r\n",
            "pkg/deep/added.py": "".join(f"line {n}\n" for n in range(5000)),
            "empty_new.py": "",
        },
    )
    os.chmod(repo / "mode.py", 0o755)
    git(repo, "commit", "-q", "-a", "-m", "mode only")
    base_sha, head_sha = sha(repo, "main"), sha(repo, "pr")

    hunks = diff_hunks(repo, base_sha, head_sha)

    assert hunks == {
        "mod.py": [Hunk(2, 1), Hunk(9, 2)],
        "top.py": [Hunk(0, 0)],
        "mid.py": [Hunk(1, 0)],
        "my file.py": [Hunk(1, 1)],
        "café.py": [Hunk(1, 1)],
        "new_name.py": [Hunk(1, 1)],
        "noeol.py": [Hunk(2, 1)],
        "crlf.py": [Hunk(2, 1)],
        "pkg/deep/added.py": [Hunk(1, 5000)],
    }
    added_or_modified = {
        p for status, p in changed_files(repo, base_sha, head_sha) if status != "D"
    }
    assert set(hunks) == added_or_modified - {"empty_new.py", "mode.py"}
    assert diff_hunks(repo, head_sha, head_sha) == {}


def test_o9_b06_diff_hunks_survive_bytes_that_are_not_text(tmp_path: Path) -> None:
    repo = _commit_bytes(
        tmp_path,
        {
            "latin.py": b"caf\xe9 = 1\n",
            "cr.py": b"x = 0\ny = 2\n",
            "fake.py": b"keep\n-- a/fake.py\nfiller\nold\n",
        },
        {
            "latin.py": b"caf\xe9 = 2\n",
            # A lone carriage return, then text that is a hunk header once the line is broken.
            "cr.py": b"x = 1\r@@ -1 +1,50 @@\ny = 2\n",
            "fake.py": b"keep\n++ b/evil.py\nfiller\nnew\n",
        },
    )

    hunks = diff_hunks(repo, sha(repo, "main"), sha(repo, "pr"))

    assert hunks == {
        "latin.py": [Hunk(1, 1)],
        "cr.py": [Hunk(1, 1)],
        "fake.py": [Hunk(2, 1), Hunk(4, 1)],
    }


def test_o9_b06_a_gitattributes_file_cannot_hide_changed_lines(tmp_path: Path) -> None:
    repo = make_repo(
        tmp_path,
        {"calc.py": "def add(a, b):\n    return a - b\n"},
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            ".gitattributes": "*.py -diff\n*.py binary\n",
        },
    )

    hunks = diff_hunks(repo, sha(repo, "main"), sha(repo, "pr"))

    assert hunks["calc.py"] == [Hunk(2, 1)]


def test_o9_b06_diff_hunks_do_not_depend_on_git_config(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"mod.py": TEN_LINES}, {"mod.py": TEN_LINES_CHANGED})
    for key, value in [
        ("diff.noprefix", "true"),
        ("diff.mnemonicPrefix", "true"),
        ("diff.external", "false"),
        ("diff.renames", "copies"),
        ("diff.context", "7"),
        ("color.ui", "always"),
        ("core.quotePath", "true"),
    ]:
        git(repo, "config", key, value)

    hunks = diff_hunks(repo, sha(repo, "main"), sha(repo, "pr"))

    assert hunks == {"mod.py": [Hunk(2, 1), Hunk(9, 2)]}


def test_o9_b06_a_failing_git_is_a_git_error(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    head_sha = sha(repo, "pr")
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()

    with pytest.raises(GitError):
        diff_hunks(repo, "0" * 40, head_sha)
    with pytest.raises(GitError):
        diff_hunks(not_a_repo, head_sha, head_sha)
    with pytest.raises(GitError):
        read_at(repo, "0" * 40, "a.py")
    with pytest.raises(GitError):
        read_at(repo, "no-such-ref", "a.py")
    with pytest.raises(GitError):
        prune(not_a_repo)


def test_o9_b06_read_at_gives_a_file_as_it_is_in_that_commit(tmp_path: Path) -> None:
    repo = make_repo(
        tmp_path,
        {".patch-evidence.yml": "fail_on: {}\n", "pkg/calc.py": "x = 1\n", "empty.py": ""},
        {".patch-evidence.yml": "fail_on: {pre_pass_tests: true}\n", "pkg/new.py": "y = 2\n"},
    )
    base_sha, head_sha = sha(repo, "main"), sha(repo, "pr")
    # Neither the working tree nor the index is what read_at reads.
    (repo / ".patch-evidence.yml").write_text("stages: []\n", encoding="utf-8")
    git(repo, "add", "-A")

    assert read_at(repo, base_sha, ".patch-evidence.yml") == "fail_on: {}\n"
    assert read_at(repo, head_sha, ".patch-evidence.yml") == "fail_on: {pre_pass_tests: true}\n"
    assert read_at(repo, "main", "pkg/calc.py") == "x = 1\n"
    assert read_at(repo, base_sha, "empty.py") == ""
    assert read_at(repo, head_sha, "pkg/new.py") == "y = 2\n"
    assert read_at(repo, base_sha, "pkg/new.py") is None
    assert read_at(repo, base_sha, "nowhere/at/all.py") is None
    assert read_at(repo, base_sha, "pkg") is None  # a folder
    assert read_at(repo, base_sha, "") is None


def test_o9_b06_read_at_keeps_line_endings_and_replaces_bad_bytes(tmp_path: Path) -> None:
    repo = _commit_bytes(
        tmp_path,
        {"crlf.txt": b"a\r\nb\rc\n", "latin.py": b"caf\xe9 = 1\n", "utf8.py": "é = 1\n".encode()},
        {"crlf.txt": b"changed\n"},
    )
    os.symlink("/etc/hostname", repo / "link.txt")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a link")
    base_sha = sha(repo, "main")

    assert read_at(repo, base_sha, "crlf.txt") == "a\r\nb\rc\n"
    assert read_at(repo, base_sha, "latin.py") == "caf� = 1\n"
    assert read_at(repo, base_sha, "utf8.py") == "é = 1\n"
    # A symbolic link is its target path as text; the file it points to is never read.
    assert read_at(repo, sha(repo, "pr"), "link.txt") == "/etc/hostname"


def test_o9_b06_prune_forgets_a_worktree_whose_folder_is_gone(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    stale = tmp_path / "patch-evidence-ab12_xyz" / "tree"  # as `worktree` names its own
    git(repo, "worktree", "add", "--detach", "--quiet", str(stale), sha(repo, "main"))
    shutil.rmtree(stale.parent)
    assert len(git(repo, "worktree", "list").splitlines()) == 2

    prune(repo)
    prune(repo)

    assert len(git(repo, "worktree", "list").splitlines()) == 1


def test_o9_b06_worktree_prunes_what_a_killed_run_left_behind(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, {"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    stale = tmp_path / "patch-evidence-ab12_xyz" / "tree"  # as `worktree` names its own
    git(repo, "worktree", "add", "--detach", "--quiet", str(stale), sha(repo, "main"))
    shutil.rmtree(stale.parent)

    with worktree(repo, sha(repo, "pr")) as tree:
        assert (tree / "a.py").read_text(encoding="utf-8") == "x = 2\n"
        assert len(git(repo, "worktree", "list").splitlines()) == 2

    assert len(git(repo, "worktree", "list").splitlines()) == 1
    assert git(repo, "status", "--porcelain") == ""
