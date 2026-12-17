"""`tests.fail_to_pass`: do the pull request's new and changed tests fail on base and pass on head?

Head's versions of the added or changed test files are run twice: against the head checkout, and
against the base checkout with those files copied in. No model decides anything.
"""

from __future__ import annotations

import ast
import os
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from patch_evidence import treefs

if TYPE_CHECKING:
    from patch_evidence.adapters.base import RunContext
    from patch_evidence.report.model import CheckResult

Outcome = Literal["pass", "fail", "error", "skip"]
Verdict = Literal["valid", "pre_pass", "broken", "error"]
VERDICTS: tuple[Verdict, ...] = ("valid", "pre_pass", "broken", "error")

DEFAULT_COMMAND: tuple[str, ...] = (sys.executable, "-m", "pytest")
_SECRET_WORDS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "API_KEY", "PRIVATE_KEY")


def is_test_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def changed_test_files(changes: Sequence[tuple[str, str]]) -> list[str]:
    """Test files the pull request adds or changes, sorted."""
    return sorted(path for status, path in changes if status in ("A", "M") and is_test_file(path))


def changed_source_files(changes: Sequence[tuple[str, str]]) -> list[str]:
    return sorted(path for _, path in changes if path.endswith(".py") and not is_test_file(path))


def scrubbed_env(tree: Path) -> dict[str, str]:
    """The environment for analysed code: no token-like variables, the checkout first on the path.

    Putting the checkout (and its ``src`` folder) first keeps an editable install of the project
    from shadowing the revision under test.
    """
    env = {
        k: v for k, v in os.environ.items() if not any(word in k.upper() for word in _SECRET_WORDS)
    }
    roots = [str(tree / "src"), str(tree)] if (tree / "src").is_dir() else [str(tree)]
    env["PYTHONPATH"] = os.pathsep.join(roots)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


@dataclass(frozen=True)
class TestRun:
    outcomes: dict[str, Outcome]
    ran: bool  # False when the command produced no readable result file


def _outcome(case: ET.Element) -> Outcome:
    for child in case:
        if child.tag == "failure":
            return "fail"
        if child.tag == "error":
            return "error"
        if child.tag == "skipped":
            return "skip"
    return "pass"


def parse_junit(path: Path) -> dict[str, Outcome]:
    """Test id (``classname::name``) to outcome; the worst outcome wins for a repeated id."""
    return _outcomes(ET.parse(path).getroot())


def parse_junit_bytes(data: bytes) -> dict[str, Outcome]:
    """:func:`parse_junit` for a JUnit XML document already read into memory."""
    return _outcomes(ET.fromstring(data))


def _outcomes(root: ET.Element) -> dict[str, Outcome]:
    order: dict[Outcome, int] = {"pass": 0, "skip": 1, "fail": 2, "error": 3}
    out: dict[str, Outcome] = {}
    for case in root.iter("testcase"):
        classname, name = case.get("classname") or "", case.get("name") or ""
        test_id = f"{classname}::{name}" if classname else name
        outcome = _outcome(case)
        if test_id not in out or order[outcome] > order[out[test_id]]:
            out[test_id] = outcome
    return out


def run_tests(
    tree: Path, files: Sequence[str], *, command: Sequence[str], timeout: float
) -> TestRun:
    """Run ``files`` in ``tree`` with the test command and read its JUnit XML."""
    with tempfile.TemporaryDirectory(prefix="patch-evidence-junit-") as tmp:
        xml = Path(tmp) / "junit.xml"
        argv = [*command, *files, f"--junitxml={xml}", "-q", "-p", "no:cacheprovider"]
        try:
            subprocess.run(
                argv,
                cwd=tree,
                env=scrubbed_env(tree),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            return TestRun({}, ran=False)
        if not xml.is_file():
            return TestRun({}, ran=False)
        try:
            return TestRun(parse_junit(xml), ran=True)
        except ET.ParseError:
            return TestRun({}, ran=False)


def overlay(head_tree: Path, base_tree: Path, files: Sequence[str]) -> None:
    """Copy head's versions of ``files`` into the base checkout.

    Both trees hold code from the pull request, so no link is followed on either side, in any
    component: such a file raises ``OSError`` (see :mod:`patch_evidence.treefs`).
    """
    for rel in files:
        treefs.copy(head_tree, base_tree, rel)


def _test_bodies(source: str) -> tuple[dict[str, str], str] | None:
    """Each test function's syntax tree by name (``Class.name`` for methods), and the rest of the
    module; ``None`` when the source does not parse."""
    try:
        module = ast.parse(source)
    except SyntaxError:
        return None
    tests: dict[str, str] = {}
    rest: list[str] = []
    for node in module.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
            "test"
        ):
            tests[node.name] = ast.dump(node)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            shared: list[str] = []
            for item in node.body:
                if isinstance(
                    item, ast.FunctionDef | ast.AsyncFunctionDef
                ) and item.name.startswith("test"):
                    tests[f"{node.name}.{item.name}"] = ast.dump(item)
                else:
                    shared.append(ast.dump(item))
            rest.append(f"class {node.name}:" + "".join(shared))
        else:
            rest.append(ast.dump(node))
    return tests, "".join(rest)


def untouched_tests(base_source: str, head_source: str) -> set[str]:
    """Names of the tests in a changed file that the pull request left exactly as they were.

    Empty when anything outside the test functions changed (a helper, a fixture, an import),
    since that can change what every test in the file does.
    """
    base, head = _test_bodies(base_source), _test_bodies(head_source)
    if base is None or head is None or base[1] != head[1]:
        return set()
    return {name for name, body in head[0].items() if base[0].get(name) == body}


def _text(data: bytes) -> str:
    """Bytes as ``read_text`` gives them: universal newlines, bad bytes replaced."""
    text = data.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _untouched_ids(base_tree: Path, head_tree: Path, files: Sequence[str]) -> set[tuple[str, str]]:
    """``(module, test name)`` of untouched tests, read before head's files are copied over."""
    out: set[tuple[str, str]] = set()
    for rel in files:
        if not treefs.is_regular_file(base_tree, rel):
            continue
        module = rel.removesuffix(".py").replace("/", ".")
        names = untouched_tests(
            _text(treefs.read_bytes(base_tree, rel)), _text(treefs.read_bytes(head_tree, rel))
        )
        out.update((module, name) for name in names)
    return out


def _is_untouched(test_id: str, untouched: set[tuple[str, str]]) -> bool:
    classname, _, name = test_id.rpartition("::")
    plain = name.split("[", 1)[0]
    for module, test in untouched:
        if classname == module and test == plain:
            return True
        if classname.startswith(module + ".") and test == f"{classname[len(module) + 1 :]}.{plain}":
            return True
    return False


def verdict(base: Outcome | None, head: Outcome) -> Verdict:
    """The verdict table of the spec; ``base`` is ``None`` when the test did not run on base."""
    if base is None or base == "error":
        return "error"
    if head == "pass":
        return "valid" if base == "fail" else "pre_pass"
    return "broken"


@dataclass(frozen=True)
class FailToPass:
    status: Literal["pass", "warn", "fail", "skipped", "error"]
    evidence: dict[str, object]


def check(
    head_tree: Path,
    base_tree: Path,
    changes: Sequence[tuple[str, str]],
    *,
    fail_on_pre_pass: bool = False,
    command: Sequence[str] = DEFAULT_COMMAND,
    timeout: float = 600.0,
) -> FailToPass:
    files = changed_test_files(changes)
    if not files:
        if changed_source_files(changes):
            return FailToPass("warn", {"reason": "no added or changed tests"})
        return FailToPass("skipped", {"reason": "no changed test files"})

    head = run_tests(head_tree, files, command=command, timeout=timeout)
    if not head.ran:
        return FailToPass("error", {"reason": "the test command gave no result on head"})
    untouched: set[tuple[str, str]] = set()
    try:
        untouched = _untouched_ids(base_tree, head_tree, files)
        overlay(head_tree, base_tree, files)
    except OSError:
        base = TestRun({}, ran=False)  # a link in either tree: nothing is copied through it
    else:
        base = run_tests(base_tree, files, command=command, timeout=timeout)

    tests: list[dict[str, str]] = []
    counts: dict[str, int] = dict.fromkeys(VERDICTS, 0)
    unchanged = 0
    for test_id in sorted(head.outcomes):
        outcome = head.outcomes[test_id]
        if outcome == "skip":
            continue
        if _is_untouched(test_id, untouched):
            unchanged += 1
            continue
        found = verdict(base.outcomes.get(test_id) if base.ran else None, outcome)
        if base.outcomes.get(test_id) == "skip":
            found = "error"
        tests.append({"id": test_id, "verdict": found})
        counts[found] += 1

    evidence: dict[str, object] = {"tests": tests, **counts, "unchanged": unchanged, "files": files}
    if not tests:
        evidence["reason"] = (
            "the changed test files hold no added or changed test"
            if unchanged
            else "no test in the changed files ran"
        )
        return FailToPass("warn", evidence)
    if counts["error"]:
        evidence["reason"] = "some tests could not run on base (for example a new module)"
    if counts["pre_pass"] and fail_on_pre_pass:
        evidence["fail_on"] = ["pre_pass_tests"]
        return FailToPass("fail", evidence)
    clean = counts["valid"] == len(tests)
    return FailToPass("pass" if clean else "warn", evidence)


MAX_TESTS_LISTED = 200


def judge(
    base: Mapping[str, Outcome] | None,
    head: Mapping[str, Outcome],
    untouched: Collection[str] = (),
    *,
    fail_on_pre_pass: bool = False,
) -> FailToPass:
    """The decision part of :func:`check`: verdicts, counts and status from two sets of outcomes."""
    from patch_evidence.report.model import clip

    left_alone = set(untouched)
    tests: list[dict[str, str]] = []
    counts: dict[str, int] = dict.fromkeys(VERDICTS, 0)
    unchanged = 0
    for test_id in sorted(head):
        outcome = head[test_id]
        if outcome == "skip":
            continue
        if test_id in left_alone:
            unchanged += 1
            continue
        on_base = None if base is None else base.get(test_id)
        found: Verdict = "error" if on_base == "skip" else verdict(on_base, outcome)
        tests.append({"id": clip(test_id), "verdict": found})
        counts[found] += 1

    evidence: dict[str, object] = {
        "tests": tests[:MAX_TESTS_LISTED],
        **counts,
        "unchanged": unchanged,
    }
    if len(tests) > MAX_TESTS_LISTED:
        evidence["truncated"] = True
    if not tests:
        evidence["reason"] = (
            "the changed test files hold no added or changed test"
            if unchanged
            else "no test in the changed files ran"
        )
        return FailToPass("warn", evidence)
    if counts["error"]:
        evidence["reason"] = "some tests could not run on base (for example a new module)"
    if counts["pre_pass"] and fail_on_pre_pass:
        evidence["fail_on"] = ["pre_pass_tests"]
        return FailToPass("fail", evidence)
    return FailToPass("pass" if counts["valid"] == len(tests) else "warn", evidence)


def _stays_inside(tree: Path, rel: str) -> bool:
    """True when no component of ``tree / rel`` that exists is a link (or anything but a folder
    on the way).

    The stage reads and copies these paths on the host, so a link committed by the pull request,
    or made by its tests, must not be followed. This is the early answer only: the reads and
    copies themselves go through :mod:`patch_evidence.treefs`, which refuses a link swapped in later.
    """
    try:
        with treefs.parent(tree, rel) as (folder, name):
            info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return True  # what is missing is made by the copy, again without following a link
    except OSError:
        return False  # a link (or a file) where a folder should be, or an unusable path
    return not stat.S_ISLNK(info.st_mode)


def _can_overlay(head_tree: Path, base_tree: Path, files: Sequence[str]) -> bool:
    return all(
        treefs.is_regular_file(head_tree, rel) and _stays_inside(base_tree, rel) for rel in files
    )


def stage(ctx: RunContext) -> CheckResult:
    """:func:`check` run through the sandbox, as the ``tests.fail_to_pass`` pipeline stage."""
    # Imported here: both modules import this one.
    from patch_evidence.adapters.base import SuiteRun, time_left
    from patch_evidence.adapters.python.tests import run_suite
    from patch_evidence.report.model import CheckResult, clip

    check_id = "tests.fail_to_pass"
    files = changed_test_files(ctx.changes)
    if not files:
        if changed_source_files(ctx.changes):
            return CheckResult(check_id, "warn", {"reason": "no added or changed tests"})
        return CheckResult(check_id, "skipped", {"reason": "no changed test files"})
    if ctx.shared.head_run is None:
        return CheckResult(check_id, "skipped", {"reason": "tests stage did not run"})

    untouched: set[tuple[str, str]] = set()
    for rel in files:
        if not _can_overlay(ctx.head_tree, ctx.base_tree, [rel]):
            continue
        try:
            untouched |= _untouched_ids(ctx.base_tree, ctx.head_tree, [rel])
        except (OSError, ValueError, RecursionError, MemoryError):
            pass  # a file that cannot be parsed has no untouched tests

    def run(tree: Path) -> SuiteRun:
        timeout = min(ctx.config.test_timeout_s, time_left(ctx))
        return run_suite(tree, ctx.config, ctx.sandbox, timeout=timeout, select=files)

    head = run(ctx.head_tree)
    if not head.ran:
        if time_left(ctx) <= 0:
            return CheckResult(check_id, "skipped", {"reason": "budget"})
        return CheckResult(check_id, "error", {"reason": "the test command gave no result on head"})

    # Checked after the head run, which may have changed either tree.
    base = SuiteRun({}, ran=False)
    if _can_overlay(ctx.head_tree, ctx.base_tree, files):
        try:
            overlay(ctx.head_tree, ctx.base_tree, files)
        except OSError:
            pass  # a link appeared after the check: base is not run
        else:
            base = run(ctx.base_tree)

    result = judge(
        base.outcomes if base.ran else None,
        head.outcomes,
        {test_id for test_id in head.outcomes if _is_untouched(test_id, untouched)},
        fail_on_pre_pass=ctx.config.fail_on.pre_pass_tests,
    )
    evidence = {**result.evidence, "files": [clip(rel) for rel in files]}
    if not base.ran and time_left(ctx) <= 0:
        evidence.update(truncated=True, reason="budget")
    return CheckResult(check_id, result.status, evidence)
