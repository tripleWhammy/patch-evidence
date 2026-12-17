"""`differential.behaviour`: which changed public units behave differently on base and head."""

from __future__ import annotations

import ast
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import libcst as cst

from patch_evidence import treefs
from patch_evidence.adapters.base import RunContext, Unit, time_left
from patch_evidence.adapters.python import tests
from patch_evidence.report.model import CheckResult, Status, clip

WORKER = "patch_evidence.adapters.python.diff_worker"
MAX_EXAMPLES_REPORTED = 3

_CHECK_ID = "differential.behaviour"
_WORKER_SKIPS = ("no_strategy", "unpicklable", "import_failed")
_EXAMPLE_KEYS = ("input", "base", "head")


@dataclass(frozen=True)
class Signature:
    params: tuple[tuple[str, str | None], ...]  # (name, annotation source or None), self excluded
    returns: str | None
    owner_init: tuple[tuple[str, str | None], ...] | None = (
        None  # the class's __init__, for methods
    )


def _statements(body: cst.BaseSuite | cst.Module) -> Sequence[object]:
    # A one-line suite (`class C: pass`) holds no definitions.
    return () if isinstance(body, cst.SimpleStatementSuite) else body.body


def _definition(statements: Sequence[object], name: str) -> cst.FunctionDef | cst.ClassDef | None:
    """The last `def` or `class` called `name` that is a direct statement of the block."""
    found = None
    for node in statements:
        if isinstance(node, cst.FunctionDef | cst.ClassDef) and node.name.value == name:
            found = node
    return found


def _annotation(module: cst.Module, annotation: cst.Annotation | None) -> str | None:
    return None if annotation is None else module.code_for_node(annotation.annotation)


def _params(
    module: cst.Module, function: cst.FunctionDef, *, bound: bool
) -> tuple[tuple[str, str | None], ...]:
    """`(name, annotation)` pairs in source order; `bound` leaves out `self` or `cls`."""
    given = function.params
    positional = [*given.posonly_params, *given.params]
    if bound:
        positional = positional[1:]
    named = [(param.name.value, param) for param in positional]
    if isinstance(given.star_arg, cst.Param):
        named.append((f"*{given.star_arg.name.value}", given.star_arg))
    named += [(param.name.value, param) for param in given.kwonly_params]
    if given.star_kwarg is not None:
        named.append((f"**{given.star_kwarg.name.value}", given.star_kwarg))
    return tuple((name, _annotation(module, param.annotation)) for name, param in named)


def _is_static(function: cst.FunctionDef) -> bool:
    return any(
        isinstance(item.decorator, cst.Name) and item.decorator.value == "staticmethod"
        for item in function.decorators
    )


def _read_signature(module: cst.Module, name: str) -> Signature | None:
    parts = name.split(".")
    statements = _statements(module)
    owner_init: tuple[tuple[str, str | None], ...] | None = None
    method = len(parts) == 2
    if method:
        owner = _definition(statements, parts[0])
        if not isinstance(owner, cst.ClassDef):
            return None
        statements = _statements(owner.body)
        init = _definition(statements, "__init__")
        owner_init = _params(module, init, bound=True) if isinstance(init, cst.FunctionDef) else ()
    elif len(parts) != 1:
        return None
    function = _definition(statements, parts[-1])
    if not isinstance(function, cst.FunctionDef):
        return None
    returns = _annotation(module, function.returns)
    params = _params(module, function, bound=method and not _is_static(function))
    return Signature(params, returns, owner_init)


def signature_of(source: str, name: str) -> Signature | None:
    try:
        # `ast` goes first: libcst can crash the interpreter on deeply nested source.
        ast.parse(source)
        return _read_signature(cst.parse_module(source), name)
    except (SyntaxError, ValueError, RecursionError, MemoryError, cst.ParserSyntaxError):
        return None


def skip_reason(base: Signature | None, head: Signature | None) -> str | None:
    if base is None:
        return "missing_on_base"
    if head is None:
        return "missing_on_head"
    if base.params != head.params or base.owner_init != head.owner_init:
        return "signature_changed"
    for name, annotation in (*head.params, *(head.owner_init or ())):
        if annotation is None or name.startswith("*"):
            return "untyped"
    return None


def _signature_in(tree: Path, unit: Unit) -> Signature | None:
    try:
        # Analysed code can write to the trees: never follow a link out of one.
        source = treefs.read_bytes(tree, unit.file).decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    return signature_of(source.removeprefix("\ufeff"), unit.name)


def _import_root(unit: Unit) -> str:
    """What is left of the unit's file once its module's own path is taken off the end."""
    path = unit.module.replace(".", "/")
    for tail in (f"{path}/__init__.py", f"{path}.py"):
        if unit.file == tail or unit.file.endswith(f"/{tail}"):
            return unit.file.removesuffix(tail)
    return ""


def _entry(
    unit: Unit,
    outcome: str,
    examples: list[dict[str, str]] | None = None,
    reason: str | None = None,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": clip(f"{unit.module}.{unit.name}"),
        "outcome": outcome,
        "diverged": outcome == "diverged",
        "examples": examples or [],
    }
    if reason is not None:
        entry["reason"] = reason
    return entry


def _text(value: str) -> str:
    # A lone surrogate is valid in JSON but cannot be written to the report as UTF-8.
    return clip(value.encode("utf-8", errors="replace").decode("utf-8"))


def _example(item: object) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    fields = cast("dict[str, object]", item)
    example: dict[str, str] = {}
    for key in _EXAMPLE_KEYS:
        value = fields.get(key)
        if not isinstance(value, str):
            return None
        example[key] = _text(value)
    return example


def _worker_entry(unit: Unit, stdout: str) -> dict[str, object] | None:
    """The entry the worker's output stands for, or None when it breaks the protocol."""
    try:
        answer: object = json.loads(stdout)
    except (ValueError, RecursionError):
        return None
    if not isinstance(answer, dict):
        return None
    fields = cast("dict[str, object]", answer)
    outcome = fields.get("outcome")
    if outcome == "same":
        return _entry(unit, "same")
    if outcome == "skipped":
        reason = fields.get("reason")
        if not isinstance(reason, str) or reason not in _WORKER_SKIPS:
            return None
        return _entry(unit, "skipped", reason=reason)
    items = fields.get("examples")
    if outcome != "diverged" or not isinstance(items, list) or not items:
        return None
    examples: list[dict[str, str]] = []
    for item in cast("list[object]", items):
        example = _example(item)
        if example is None:
            return None
        examples.append(example)
    return _entry(unit, "diverged", examples[:MAX_EXAMPLES_REPORTED])


def compare_unit(ctx: RunContext, unit: Unit) -> dict[str, object]:
    reason = skip_reason(_signature_in(ctx.base_tree, unit), _signature_in(ctx.head_tree, unit))
    if reason is not None:
        return _entry(unit, "skipped", reason=reason)
    budget = ctx.config.budget
    root = _import_root(unit)
    argv = [
        tests.command_argv("python", ctx.head_tree)[0],
        "-m",
        WORKER,
        "--base-root",
        str(ctx.base_tree / root),
        "--head-root",
        str(ctx.head_tree / root),
        "--module",
        unit.module,
        "--name",
        unit.name,
        "--max-examples",
        str(budget.max_examples),
        "--per-call-timeout",
        str(budget.per_call_timeout_s),
        "--seed",
        str(ctx.seed),
        "--max-reported",
        str(MAX_EXAMPLES_REPORTED),
    ]
    limit = budget.max_examples * budget.per_call_timeout_s * 2 + 30
    result = ctx.sandbox.run(argv, cwd=ctx.head_tree, timeout=min(time_left(ctx), limit))
    if result.timed_out:
        return _entry(unit, "skipped", reason="timeout")
    entry = _worker_entry(unit, result.stdout) if result.returncode == 0 else None
    return entry or _entry(unit, "skipped", reason="worker_failed")


def summarise(units: Sequence[Mapping[str, object]]) -> CheckResult:
    outcomes = [unit.get("outcome") for unit in units]
    diverged = outcomes.count("diverged")
    compared = diverged + outcomes.count("same")
    evidence: dict[str, object] = {
        "compared": compared,
        "diverged": diverged,
        "skipped": outcomes.count("skipped"),
        "units": [dict(unit) for unit in units],
    }
    status: Status = "pass"
    if not units:
        status = "skipped"
        evidence["reason"] = "no changed public units"
    elif diverged:
        status = "warn"
    elif not compared:
        status = "skipped"
        evidence["reason"] = "no comparable units"
    return CheckResult(_CHECK_ID, status, evidence)


def stage(ctx: RunContext) -> CheckResult:
    if ctx.shared.units is None:
        return CheckResult(_CHECK_ID, "skipped", {"reason": "diff stage did not run"})
    entries: list[dict[str, object]] = []
    out_of_time = False
    for unit in ctx.shared.units:
        if not unit.public:
            continue
        if time_left(ctx) <= 0:
            out_of_time = True
            break
        entries.append(compare_unit(ctx, unit))
    result = summarise(entries)
    if out_of_time:
        result.evidence["truncated"] = True
        result.evidence["reason"] = "budget"
    return result
