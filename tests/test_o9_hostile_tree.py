"""Host-side file access must not follow links out of a tree the pull request controls.

Each test builds a tree holding a linked file, a linked parent folder, or a link swapped in while
the (fake) tests run, next to an ``outside`` folder that stands for the rest of the host. Nothing
in ``outside`` may change and nothing read from it may reach a result.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from patch_evidence import treefs
from patch_evidence.adapters.base import SuiteRun, source_files
from patch_evidence.adapters.python import coverage, differential, fail_to_pass, mutate_run
from patch_evidence.adapters.python import tests as suite
from patch_evidence.adapters.python.mutate import Mutant
from patch_evidence.config import Config
from patch_evidence.sandbox import RunResult
from tests.o9_support import FakeSandbox, make_ctx

SECRET = b"host secret\n"
JUNIT_PASS = b'<testsuite><testcase classname="tests.test_calc" name="test_below"/></testsuite>'


def snapshot(root: Path) -> dict[str, tuple[str, bytes]]:
    """Every entry below ``root``: its kind and, for a file, its bytes (links not followed)."""
    out: dict[str, tuple[str, bytes]] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(current) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = ("link", os.readlink(path).encode())
            elif path.is_dir():
                out[rel] = ("dir", b"")
            else:
                out[rel] = ("file", path.read_bytes())
    return out


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    (folder / "tests").mkdir(parents=True)
    (folder / "secret.txt").write_bytes(SECRET)
    (folder / "calc.py").write_bytes(SECRET)
    (folder / "junit.xml").write_bytes(JUNIT_PASS)
    (folder / "coverage.db").write_bytes(SECRET)
    (folder / "tests" / "test_calc.py").write_bytes(SECRET)
    return folder


def make_tree(root: Path, files: dict[str, bytes]) -> Path:
    root.mkdir(parents=True)
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def junit_target(argv: Sequence[str]) -> Path:
    for word in argv:
        if word.startswith("--junitxml="):
            return Path(word.removeprefix("--junitxml="))
    raise AssertionError("no --junitxml in the argv")


# --- treefs on its own -------------------------------------------------------------------------


def test_o9_hostile_tree_linked_file_is_refused_and_replaced_not_written_through(
    tmp_path: Path, outside: Path
) -> None:
    tree = make_tree(tmp_path / "tree", {"real.py": b"x = 1\n"})
    (tree / "link.py").symlink_to(outside / "secret.txt")
    before = snapshot(outside)

    with pytest.raises(OSError):
        treefs.read_bytes(tree, "link.py")
    with pytest.raises(OSError):
        treefs.copy(tree, tmp_path / "other", "link.py")
    assert not treefs.is_regular_file(tree, "link.py")

    treefs.write_bytes(tree, "link.py", b"y = 2\n")
    assert not (tree / "link.py").is_symlink()
    assert (tree / "link.py").read_bytes() == b"y = 2\n"

    (tree / "gone.py").symlink_to(outside / "secret.txt")
    treefs.unlink(tree, "gone.py")
    treefs.remove(tree, "real.py")
    assert not (tree / "gone.py").exists() and not (tree / "real.py").exists()
    assert snapshot(outside) == before


def test_o9_hostile_tree_linked_parent_folder_is_refused_everywhere(
    tmp_path: Path, outside: Path
) -> None:
    tree = make_tree(tmp_path / "tree", {})
    (tree / "pkg").symlink_to(outside, target_is_directory=True)
    (tree / "deep").mkdir()
    (tree / "deep" / "pkg").symlink_to(outside, target_is_directory=True)
    before = snapshot(outside)

    for rel in ("pkg/secret.txt", "deep/pkg/secret.txt", "deep/pkg/tests/test_calc.py"):
        with pytest.raises(OSError):
            treefs.read_bytes(tree, rel)
        with pytest.raises(OSError):
            treefs.write_bytes(tree, rel, b"overwritten", create_parents=True)
        with pytest.raises(OSError):
            treefs.unlink(tree, rel)
        with pytest.raises(OSError):
            treefs.remove(tree, rel)
        with pytest.raises(OSError):
            treefs.copy_out(tree, rel, tmp_path / "copied")
        assert not treefs.is_regular_file(tree, rel)
    with pytest.raises(OSError):
        treefs.makedirs(tree, "pkg/new")
    with pytest.raises(OSError):
        list(treefs.walk(tree, "pkg"))
    assert [where for where, _, _ in treefs.walk(tree)] == [".", "deep"]
    assert snapshot(outside) == before
    assert not (tmp_path / "copied").exists()


@pytest.mark.parametrize("rel", ["../outside/secret.txt", "/etc/hostname", "", ".", "a/../.."])
def test_o9_hostile_tree_paths_that_leave_the_tree_are_refused(tmp_path: Path, rel: str) -> None:
    tree = make_tree(tmp_path / "tree", {"a/x.py": b""})
    with pytest.raises(OSError):
        treefs.read_bytes(tree, rel)


def test_o9_hostile_tree_a_pipe_is_not_read(tmp_path: Path) -> None:
    tree = make_tree(tmp_path / "tree", {})
    os.mkfifo(tree / "pipe")
    with pytest.raises(OSError):
        treefs.read_bytes(tree, "pipe")  # would block forever if it were opened for reading


def test_o9_hostile_tree_rename_replaces_a_hard_link_instead_of_writing_through_it(
    tmp_path: Path, outside: Path
) -> None:
    tree = make_tree(tmp_path / "tree", {})
    os.link(outside / "calc.py", tree / "calc.py")
    treefs.write_bytes(tree, "calc.py", b"mutated\n")
    assert (outside / "calc.py").read_bytes() == SECRET
    assert (tree / "calc.py").read_bytes() == b"mutated\n"


# --- mutation: run_mutant -----------------------------------------------------------------------

HEAD_CALC = b"def is_below(a, b):\n    return a < b\n"
MUTANT_SRC = "def is_below(a, b):\n    return a <= b\n"


def _mutant_ctx(
    tmp_path: Path, file: str, during: Callable[[Path], None]
) -> tuple[Path, mutate_run.RunContext]:
    base = make_tree(tmp_path / "base", {file: HEAD_CALC})
    head = make_tree(tmp_path / "head", {file: HEAD_CALC})

    def answer(argv: Sequence[str]) -> RunResult:
        during(head)
        target = junit_target(argv)
        if target.parent.is_dir() and not target.parent.is_symlink():
            target.write_bytes(JUNIT_PASS)
        return RunResult(returncode=0, stdout="", stderr="")

    ctx = make_ctx(base, head, sandbox=FakeSandbox(answer), changes=[("M", file)], hunks={})
    return head, ctx


def test_o9_hostile_tree_run_mutant_does_not_write_back_through_a_link_swapped_in(
    tmp_path: Path, outside: Path
) -> None:
    def swap(head: Path) -> None:
        (head / "calc.py").unlink()
        (head / "calc.py").symlink_to(outside / "calc.py")

    head, ctx = _mutant_ctx(tmp_path, "calc.py", swap)
    before = snapshot(outside)
    mutant = Mutant("calc.py", 2, 13, "cmp", MUTANT_SRC)
    mutate_run.run_mutant(ctx, mutant, ["tests/test_calc.py::test_below"], 10.0)
    assert snapshot(outside) == before
    assert not (head / "calc.py").is_symlink()
    assert (head / "calc.py").read_bytes() == HEAD_CALC


def test_o9_hostile_tree_run_mutant_refuses_a_parent_folder_swapped_for_a_link(
    tmp_path: Path, outside: Path
) -> None:
    def swap(head: Path) -> None:
        shutil.rmtree(head / "pkg")
        (head / "pkg").symlink_to(outside, target_is_directory=True)

    _, ctx = _mutant_ctx(tmp_path, "pkg/calc.py", swap)
    before = snapshot(outside)
    mutant = Mutant("pkg/calc.py", 2, 13, "cmp", MUTANT_SRC)
    with pytest.raises(OSError):
        mutate_run.run_mutant(ctx, mutant, ["tests/test_calc.py::test_below"], 10.0)
    assert snapshot(outside) == before


def test_o9_hostile_tree_run_mutant_refuses_a_committed_linked_file(
    tmp_path: Path, outside: Path
) -> None:
    _, ctx = _mutant_ctx(tmp_path, "calc.py", lambda head: None)
    (ctx.head_tree / "calc.py").unlink()
    (ctx.head_tree / "calc.py").symlink_to(outside / "calc.py")
    before = snapshot(outside)
    with pytest.raises(OSError):
        mutate_run.run_mutant(ctx, Mutant("calc.py", 2, 13, "cmp", MUTANT_SRC), ["t"], 10.0)
    assert snapshot(outside) == before


# --- tests.run_suite: the result folder ----------------------------------------------------------


def test_o9_hostile_tree_run_suite_does_not_use_a_linked_result_folder(
    tmp_path: Path, outside: Path
) -> None:
    tree = make_tree(tmp_path / "tree", {})
    (tree / ".patch-evidence").symlink_to(outside, target_is_directory=True)
    before = snapshot(outside)
    sandbox = FakeSandbox(lambda argv: RunResult(returncode=0, stdout="", stderr=""))
    run = suite.run_suite(tree, Config(), sandbox, timeout=10.0)
    assert not run.ran
    assert snapshot(outside) == before


def test_o9_hostile_tree_run_suite_ignores_a_result_folder_swapped_in_during_the_run(
    tmp_path: Path, outside: Path
) -> None:
    tree = make_tree(tmp_path / "tree", {})

    def answer(argv: Sequence[str]) -> RunResult:
        shutil.rmtree(tree / ".patch-evidence")
        (tree / ".patch-evidence").symlink_to(outside, target_is_directory=True)
        return RunResult(returncode=0, stdout="", stderr="")

    before = snapshot(outside)
    run = suite.run_suite(tree, Config(), FakeSandbox(answer), timeout=10.0)
    assert not run.ran  # outside/junit.xml holds a passing result: it must not be read
    assert snapshot(outside) == before  # ...nor unlinked


def test_o9_hostile_tree_run_suite_ignores_a_result_file_swapped_for_a_link(
    tmp_path: Path, outside: Path
) -> None:
    tree = make_tree(tmp_path / "tree", {})

    def answer(argv: Sequence[str]) -> RunResult:
        junit_target(argv).symlink_to(outside / "junit.xml")
        return RunResult(returncode=0, stdout="", stderr="")

    before = snapshot(outside)
    run = suite.run_suite(tree, Config(), FakeSandbox(answer), timeout=10.0)
    assert not run.ran
    assert snapshot(outside) == before


# --- tests.fail_to_pass: overlay, check() and stage() -----------------------------------------

TEST_FILE = "tests/test_calc.py"
TEST_SRC = b"def test_below():\n    assert True\n"


def test_o9_hostile_tree_overlay_refuses_links_on_either_side(
    tmp_path: Path, outside: Path
) -> None:
    before = snapshot(outside)
    # A linked test file on head.
    head = make_tree(tmp_path / "h1", {})
    (head / "tests").mkdir()
    (head / TEST_FILE).symlink_to(outside / "secret.txt")
    base = make_tree(tmp_path / "b1", {})
    with pytest.raises(OSError):
        fail_to_pass.overlay(head, base, [TEST_FILE])
    assert not (base / TEST_FILE).exists()
    # A linked parent folder on base.
    head = make_tree(tmp_path / "h2", {TEST_FILE: TEST_SRC})
    base = make_tree(tmp_path / "b2", {})
    (base / "tests").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        fail_to_pass.overlay(head, base, [TEST_FILE])
    # A linked file on base is replaced, not written through.
    base = make_tree(tmp_path / "b3", {})
    (base / "tests").mkdir()
    (base / TEST_FILE).symlink_to(outside / "secret.txt")
    fail_to_pass.overlay(head, base, [TEST_FILE])
    assert (base / TEST_FILE).read_bytes() == TEST_SRC
    assert snapshot(outside) == before


def test_o9_hostile_tree_check_does_not_copy_into_a_linked_base_folder(
    tmp_path: Path, outside: Path
) -> None:
    head = make_tree(tmp_path / "head", {TEST_FILE: TEST_SRC})
    base = make_tree(tmp_path / "base", {})
    (base / "tests").symlink_to(outside, target_is_directory=True)
    before = snapshot(outside)
    result = fail_to_pass.check(head, base, [("A", TEST_FILE)], timeout=120.0)
    assert result.status in ("warn", "pass", "error")
    assert snapshot(outside) == before


def test_o9_hostile_tree_fail_to_pass_stage_refuses_a_base_folder_swapped_in_during_the_head_run(
    tmp_path: Path, outside: Path
) -> None:
    head = make_tree(tmp_path / "head", {TEST_FILE: TEST_SRC})
    base = make_tree(tmp_path / "base", {"tests/__init__.py": b""})
    runs: list[Path] = []

    def answer(argv: Sequence[str]) -> RunResult:
        target = junit_target(argv)
        tree = head if target.is_relative_to(head) else base
        runs.append(tree)
        if tree == head:
            shutil.rmtree(base / "tests")
            (base / "tests").symlink_to(outside, target_is_directory=True)
        target.write_bytes(JUNIT_PASS)
        return RunResult(returncode=0, stdout="", stderr="")

    ctx = make_ctx(base, head, sandbox=FakeSandbox(answer), changes=[("A", TEST_FILE)], hunks={})
    ctx.shared.head_run = SuiteRun({}, ran=True)
    before = snapshot(outside)
    result = fail_to_pass.stage(ctx)
    assert runs == [head]  # base is not run once its folder is a link
    assert result.id == "tests.fail_to_pass"
    assert snapshot(outside) == before


# --- coverage.measure: the data folder ---------------------------------------------------------


def test_o9_hostile_tree_coverage_never_follows_its_data_folder(
    tmp_path: Path, outside: Path
) -> None:
    base = make_tree(tmp_path / "base", {"calc.py": HEAD_CALC})
    head = make_tree(tmp_path / "head", {"calc.py": HEAD_CALC})
    folder = head / coverage.DATA_DIR

    def answer(argv: Sequence[str]) -> RunResult:
        target = junit_target(argv)
        target.write_bytes(JUNIT_PASS)
        shutil.rmtree(folder)
        folder.symlink_to(outside, target_is_directory=True)
        return RunResult(returncode=0, stdout="", stderr="")

    ctx = make_ctx(base, head, sandbox=FakeSandbox(answer), changes=[("M", "calc.py")], hunks={})
    before = snapshot(outside)
    assert coverage.measure(ctx) is None  # outside/coverage.db is never opened
    assert snapshot(outside) == before
    assert not os.path.lexists(folder)  # the swapped-in link was removed, not its target
    # A link committed in the tree in place of the folder: it is removed, its target is not.
    folder.symlink_to(outside, target_is_directory=True)
    ctx = make_ctx(base, head, sandbox=FakeSandbox(), changes=[("M", "calc.py")], hunks={})
    assert coverage.measure(ctx) is None
    assert snapshot(outside) == before
    assert not folder.is_symlink()


# --- readers: source files, units, signatures ---------------------------------------------------


def test_o9_hostile_tree_readers_skip_linked_files_and_folders(
    tmp_path: Path, outside: Path
) -> None:
    tree = make_tree(tmp_path / "tree", {"src/pkg/ok.py": b"def f(x: int) -> int:\n    return x\n"})
    (tree / "src" / "pkg" / "leak.py").symlink_to(outside / "calc.py")
    (tree / "src" / "linked").symlink_to(outside, target_is_directory=True)
    (tree / "lib").symlink_to(tree / "src", target_is_directory=True)
    assert source_files(tree, ["src", "lib", "src/linked"]) == ["src/pkg/ok.py"]

    unit = differential.Unit(
        file="src/linked/calc.py",
        module="calc",
        name="is_below",
        kind="function",
        start=1,
        end=2,
        public=True,
    )
    assert differential._signature_in(tree, unit) is None  # pyright: ignore[reportPrivateUsage]
