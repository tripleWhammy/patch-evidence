"""A run removes the worktrees this tool made and leaves everyone else's alone."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from patch_evidence.workspace import prune, worktree
from tests.o9_support import git, make_repo, sha

OWN = "patch-evidence-ab12_xyz"


def _repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path, {"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})


def _add(repo: Path, path: Path) -> Path:
    path.parent.mkdir(exist_ok=True)
    git(repo, "worktree", "add", "--detach", "--quiet", str(path), sha(repo, "main"))
    return path


def _entries(repo: Path) -> int:
    """Entries in git's own folder, including half-made ones that `worktree list` hides."""
    folder = repo / ".git" / "worktrees"
    return len(list(folder.iterdir())) if folder.exists() else 0


@pytest.mark.parametrize(
    "name", ["stale", "patch-evidence-notes/tree", f"{OWN}/other", f"my-{OWN}/tree"]
)
def test_someone_elses_missing_worktree_is_kept(tmp_path: Path, name: str) -> None:
    repo = _repo(tmp_path)
    theirs = _add(repo, tmp_path / name)
    shutil.rmtree(theirs if theirs.parent == tmp_path else theirs.parent)

    with worktree(repo, sha(repo, "pr")):
        pass

    assert _entries(repo) == 1


def test_an_entry_another_process_is_still_creating_is_kept(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    half_made = repo / ".git" / "worktrees" / "theirs"
    half_made.mkdir(parents=True)

    with worktree(repo, sha(repo, "pr")):
        pass

    assert half_made.is_dir()


@pytest.mark.parametrize("locked", [False, True])
def test_what_a_killed_run_left_behind_is_removed(tmp_path: Path, locked: bool) -> None:
    repo = _repo(tmp_path)
    left = _add(repo, tmp_path / OWN / "tree")
    if locked:
        git(repo, "worktree", "lock", str(left))
    shutil.rmtree(left.parent)

    prune(repo)
    prune(repo)

    assert _entries(repo) == 0


def test_another_run_that_is_still_starting_is_kept(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    starting = _add(repo, tmp_path / OWN / "tree")
    shutil.rmtree(starting)  # its temporary folder is there, its checkout is not yet

    prune(repo)

    assert _entries(repo) == 1


@pytest.mark.parametrize("damage", ["missing", "garbage", "locked", "folder gone"])
def test_a_damaged_checkout_leaves_no_entry(tmp_path: Path, damage: str) -> None:
    repo = _repo(tmp_path)

    with worktree(repo, sha(repo, "pr")) as tree:
        if damage == "missing":
            (tree / ".git").unlink()
        elif damage == "garbage":
            (tree / ".git").write_text("nonsense\n", encoding="utf-8")
        elif damage == "locked":
            git(repo, "worktree", "lock", str(tree))
        else:
            shutil.rmtree(tree)

    assert _entries(repo) == 0
    assert not tree.parent.exists()


def test_the_folder_name_is_the_one_prune_looks_for(tmp_path: Path) -> None:
    """The names tempfile gives must stay the ones `prune` recognises."""
    repo = _repo(tmp_path)

    with worktree(repo, sha(repo, "pr")) as tree:
        name = tree.parent.name

    with tempfile.TemporaryDirectory() as other:
        left = _add(repo, Path(other) / name / "tree")
        shutil.rmtree(left.parent)
        prune(repo)

    assert _entries(repo) == 0
