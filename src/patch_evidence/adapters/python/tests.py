"""`tests.delta`: install each revision, run the test command on base and head, compare."""

from __future__ import annotations

import atexit
import contextlib
import functools
import importlib.util
import os
import shlex
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from patch_evidence import treefs
from patch_evidence.adapters.base import RunContext, SuiteRun, time_left
from patch_evidence.adapters.python.fail_to_pass import parse_junit_bytes
from patch_evidence.config import Config
from patch_evidence.report.model import CheckResult, Status, clip
from patch_evidence.sandbox import Sandbox, scrubbed_env

VENV_DIR = ".patch-evidence-venv"
RESULT_DIR = ".patch-evidence"
RESULT_FILE = f"{RESULT_DIR}/junit.xml"
MAX_LISTED = 50
NOT_STARTED = "the result folder could not be prepared"
TOOL_PACKAGES: tuple[str, ...] = ("patch_evidence", "coverage")


def _venv_python(tree: Path) -> Path:
    return tree / VENV_DIR / "bin" / "python"


def _venv_env(tree: Path) -> dict[str, str]:
    venv = tree / VENV_DIR
    path = os.environ.get("PATH", os.defpath)
    return {"VIRTUAL_ENV": str(venv), "PATH": str(venv / "bin") + os.pathsep + path}


@functools.cache
def _tool_import_root() -> str | None:
    """A host folder holding only the tool's own packages, for a tree venv's `PYTHONPATH`.

    A tree venv is made by `sys.executable -m venv --system-site-packages`. When the tool itself
    runs in a venv, that venv's base is the base interpreter, so its system site packages are not
    the tool's and the pytest plugin (`patch_evidence`, `coverage`) cannot be imported (D11). This
    folder links just those packages, so nothing else of the tool's environment (its pytest, for
    one) shadows what the install put in the tree venv. `PYTHONPATH` comes before site packages,
    so a `coverage` the install put there gives way to the tool's, the one whose data the tool
    reads back. The folder lives outside the analysed tree and is removed when the process exits.
    `None` when the tool does not run in a venv (its packages are then the system site packages)
    or the folder cannot be made.
    """
    if sys.prefix == sys.base_prefix:
        return None
    root = Path(tempfile.mkdtemp(prefix="patch-evidence-tool-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    try:
        for name in TOOL_PACKAGES:
            spec = importlib.util.find_spec(name)
            if spec is None or spec.origin is None:
                continue
            (root / name).symlink_to(Path(spec.origin).parent, target_is_directory=True)
    except (OSError, ImportError, ValueError):
        return None
    return str(root)


def command_argv(command: str, tree: Path) -> list[str]:
    words = shlex.split(command)
    if not words:
        raise ValueError("empty command")
    if words[0] in ("python", "python3"):
        python = _venv_python(tree)
        words[0] = str(python) if python.exists() else sys.executable
    return words


def install(tree: Path, config: Config, sandbox: Sandbox, *, timeout: float) -> str | None:
    if config.install_command is None:
        return None
    made = sandbox.run(
        [sys.executable, "-m", "venv", "--system-site-packages", VENV_DIR],
        cwd=tree,
        timeout=timeout,
    )
    if made.timed_out:
        return "install timed out"
    if made.returncode != 0:
        return "install failed"
    try:
        argv = command_argv(config.install_command, tree)
    except ValueError:
        return "install failed"
    done = sandbox.run(argv, cwd=tree, timeout=timeout, env=_venv_env(tree))
    if done.timed_out:
        return "install timed out"
    if done.returncode != 0:
        return "install failed"
    return None


def run_suite(
    tree: Path,
    config: Config,
    sandbox: Sandbox,
    *,
    timeout: float,
    select: Sequence[str] = (),
    extra_args: Sequence[str] = (),
    extra_env: Mapping[str, str] | None = None,
) -> SuiteRun:
    try:
        command = command_argv(config.test_command, tree)
    except ValueError:
        return SuiteRun({}, ran=False, reason="bad test command")
    # Analysed code runs in the tree and can change it at any time: the result folder and file
    # are made, read and removed only through `treefs`, which follows no link.
    result_file = tree / RESULT_FILE
    try:
        treefs.makedirs(tree, RESULT_DIR)
        treefs.remove(tree, RESULT_FILE)
    except OSError:
        return SuiteRun({}, ran=False, reason=NOT_STARTED)
    argv = [
        *command,
        *select,
        f"--junitxml={result_file}",
        "-q",
        "-p",
        "no:cacheprovider",
        *extra_args,
    ]
    env: dict[str, str] = {}
    if _venv_python(tree).exists():
        env.update(_venv_env(tree))
        tool_root = _tool_import_root() if sandbox.kind == "none" else None
        if tool_root is not None:
            # After the tree's own entries, which the sandbox would set on its own.
            env["PYTHONPATH"] = scrubbed_env({}, tree)["PYTHONPATH"] + os.pathsep + tool_root
    if extra_env:
        env.update(extra_env)
    try:
        result = sandbox.run(argv, cwd=tree, timeout=timeout, env=env or None)
        if result.timed_out:
            return SuiteRun({}, ran=False, duration_s=result.duration_s, reason="timeout")
        try:
            outcomes = parse_junit_bytes(treefs.read_bytes(tree, RESULT_FILE))
        except (OSError, ET.ParseError, ValueError):
            return SuiteRun({}, ran=False, duration_s=result.duration_s, reason="no result file")
        return SuiteRun(outcomes, ran=True, duration_s=result.duration_s)
    finally:
        with contextlib.suppress(OSError):
            treefs.remove(tree, RESULT_FILE)


def _listed(ids: Collection[str]) -> tuple[list[str], bool]:
    ordered = sorted(ids)
    return [clip(item) for item in ordered[:MAX_LISTED]], len(ordered) > MAX_LISTED


def delta(base: SuiteRun, head: SuiteRun, flaky: Collection[str] = ()) -> dict[str, object]:
    flaky_ids = set(flaky)
    head_out = head.outcomes
    if not base.ran:
        new_failures: set[str] = set()
        fixed: set[str] = set()
        added, removed = len(head_out), 0
    else:
        base_out = base.outcomes
        bad = ("fail", "error")
        new_failures = {
            i
            for i, o in head_out.items()
            if o in bad and base_out.get(i) == "pass" and i not in flaky_ids
        }
        fixed = {i for i, o in base_out.items() if o in bad and head_out.get(i) == "pass"}
        added = sum(1 for i in head_out if i not in base_out)
        removed = sum(1 for i in base_out if i not in head_out)
    evidence: dict[str, object] = {}
    cut = False
    for key, ids in (("new_failures", new_failures), ("fixed", fixed), ("flaky", flaky_ids)):
        listed, was_cut = _listed(ids)
        evidence[key] = listed
        cut = cut or was_cut
    evidence["added"] = added
    evidence["removed"] = removed
    if cut:
        evidence["truncated"] = True
    return evidence


CHECK_ID = "tests.delta"


def stage(ctx: RunContext) -> CheckResult:
    config, shared = ctx.config, ctx.shared

    def limit() -> float:
        return min(config.test_timeout_s, time_left(ctx))

    def failed(reason: str) -> CheckResult:
        if time_left(ctx) <= 0:
            return CheckResult(CHECK_ID, "skipped", {"reason": "budget"})
        return CheckResult(CHECK_ID, "error", {"reason": reason})

    if not shared.installed:
        problem = install(ctx.base_tree, config, ctx.sandbox, timeout=limit())
        if problem is None:
            problem = install(ctx.head_tree, config, ctx.sandbox, timeout=limit())
        ctx.sandbox.network_off()
        if problem is not None:
            return failed(problem)
        shared.installed = True

    base_run = run_suite(ctx.base_tree, config, ctx.sandbox, timeout=limit())
    shared.base_run = base_run
    head_run = run_suite(ctx.head_tree, config, ctx.sandbox, timeout=limit())
    if not head_run.ran:
        return failed(head_run.reason)
    shared.head_run = head_run

    flaky: list[str] = []
    out_of_time = False
    if any(o in ("fail", "error") for o in head_run.outcomes.values()):
        if time_left(ctx) <= 0:
            out_of_time = True
        else:
            retry = run_suite(ctx.head_tree, config, ctx.sandbox, timeout=limit())
            if retry.ran:
                flaky = [
                    i
                    for i, o in head_run.outcomes.items()
                    if o in ("fail", "error") and retry.outcomes.get(i) == "pass"
                ]

    evidence = delta(base_run, head_run, flaky)
    status: Status = "pass"
    if evidence["new_failures"] and config.fail_on.new_test_failures:
        status = "fail"
        evidence["fail_on"] = ["new_test_failures"]
    elif evidence["new_failures"] or evidence["flaky"] or not base_run.ran:
        status = "warn"
    if not base_run.ran:
        evidence["reason"] = f"no base result: {base_run.reason}"
    if out_of_time:
        evidence["truncated"] = True
        evidence["reason"] = "budget"
    return CheckResult(CHECK_ID, status, evidence)
