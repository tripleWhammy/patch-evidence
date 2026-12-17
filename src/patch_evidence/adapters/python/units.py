"""`diff.units`: the functions and methods a pull request changes, found with libcst."""

from __future__ import annotations

import ast
from collections.abc import Sequence
from typing import Literal, TypeGuard

from patch_evidence import treefs
from patch_evidence.adapters.base import RunContext, Unit, module_name, source_files
from patch_evidence.report.model import CheckResult, clip
from patch_evidence.workspace import Hunk

MAX_UNITS = 200


def _is_def(node: ast.stmt) -> TypeGuard[ast.FunctionDef | ast.AsyncFunctionDef]:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))


def _make(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    name: str,
    kind: Literal["function", "method"],
    file: str,
    module: str,
) -> Unit:
    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    end = node.end_lineno if node.end_lineno is not None else node.lineno
    return Unit(
        file=file,
        module=module,
        name=name,
        kind=kind,
        start=start,
        end=end,
        public=not any(part.startswith("_") for part in name.split(".")),
    )


def units_in(source: str, file: str, module: str) -> list[Unit]:
    if not source.strip():
        return []
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    units: list[Unit] = []
    for node in tree.body:
        if _is_def(node):
            units.append(_make(node, node.name, "function", file, module))
        elif isinstance(node, ast.ClassDef):
            for inner in node.body:
                if _is_def(inner):
                    units.append(_make(inner, f"{node.name}.{inner.name}", "method", file, module))
    units.sort(key=lambda u: u.start)
    return units


def _touches(unit: Unit, hunk: Hunk) -> bool:
    if hunk.count > 0:
        return hunk.start <= unit.end and hunk.start + hunk.count - 1 >= unit.start
    return unit.start <= hunk.start < unit.end


def changed_units(source: str, file: str, module: str, hunks: Sequence[Hunk]) -> list[Unit]:
    if not hunks:
        return []
    return [u for u in units_in(source, file, module) if any(_touches(u, h) for h in hunks)]


def stage(ctx: RunContext) -> CheckResult:
    listed = set(source_files(ctx.head_tree, ctx.config.src))
    files = sorted(
        {path for status, path in ctx.changes if status in ("A", "M") and path in listed}
    )
    units: list[Unit] = []
    for path in files:
        try:
            text = treefs.read_bytes(ctx.head_tree, path).decode("utf-8", errors="replace")
        except OSError:
            continue
        module = module_name(path, ctx.config.src)
        units.extend(changed_units(text, path, module, ctx.hunks.get(path, ())))
    ctx.shared.units = units
    rows: list[object] = [
        {
            "file": clip(u.file),
            "name": clip(f"{u.module}.{u.name}"),
            "kind": u.kind,
            "lines": [u.start, u.end],
        }
        for u in units[:MAX_UNITS]
    ]
    evidence: dict[str, object] = {"files": len(files), "units": rows}
    if len(units) > MAX_UNITS:
        evidence["truncated"] = True
    if not units:
        evidence["reason"] = "no changed units"
        return CheckResult(id="diff.units", status="skipped", evidence=evidence)
    return CheckResult(id="diff.units", status="pass", evidence=evidence)
