"""Mutants of changed lines: the libcst mutator, its operators, order and seeded sampling."""

from __future__ import annotations

import ast
import random
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import libcst as cst
from libcst.metadata import CodeRange, MetadataWrapper, PositionProvider

from patch_evidence import treefs
from patch_evidence.adapters.base import source_files
from patch_evidence.workspace import Hunk, changed_lines

FAMILIES: tuple[str, ...] = ("arith", "cmp", "bool", "const", "ret", "del")
MAX_CANDIDATES = 1000


@dataclass(frozen=True)
class Mutant:
    file: str  # repository-relative POSIX path
    line: int  # 1-based line of the mutated node
    column: int  # 0-based column of the mutated node
    operator: str  # for example "cmp:<\u2192<="
    source: str  # the whole module with this one mutation applied


_ARROW = "\u2192"

# libcst operator node -> (family, text of the operator, text that replaces it).
_OPERATORS: Mapping[type[cst.CSTNode], tuple[str, str, str]] = {
    cst.Add: ("arith", "+", "-"),
    cst.Subtract: ("arith", "-", "+"),
    cst.Multiply: ("arith", "*", "/"),
    cst.Divide: ("arith", "/", "*"),
    cst.FloorDivide: ("arith", "//", "/"),
    cst.Modulo: ("arith", "%", "*"),
    cst.LessThan: ("cmp", "<", "<="),
    cst.LessThanEqual: ("cmp", "<=", "<"),
    cst.GreaterThan: ("cmp", ">", ">="),
    cst.GreaterThanEqual: ("cmp", ">=", ">"),
    cst.Equal: ("cmp", "==", "!="),
    cst.NotEqual: ("cmp", "!=", "=="),
    cst.Is: ("cmp", "is", "is not"),
    cst.IsNot: ("cmp", "is not", "is"),
    cst.In: ("cmp", "in", "not in"),
    cst.NotIn: ("cmp", "not in", "in"),
    cst.And: ("bool", "and", "or"),
    cst.Or: ("bool", "or", "and"),
}

_NEWLINE = re.compile(r"\r\n|\r|\n")
_AFTER_NOT = re.compile(r"(?:[ \t\f]|\\(?:\r\n|\r|\n))*")


@dataclass(frozen=True, order=True)
class _Edit:
    """One mutation, not yet applied. Field order is the order mutants are listed in."""

    line: int
    column: int
    operator: str
    start: int  # offsets into the source of the text that is replaced
    end: int
    text: str


def _is_docstring(statement: cst.CSTNode) -> bool:
    if not isinstance(statement, cst.Expr):
        return False
    pending: list[cst.BaseExpression] = [statement.value]
    while pending:
        part = pending.pop()
        if isinstance(part, cst.ConcatenatedString):
            pending += (part.left, part.right)
        elif not isinstance(part, cst.SimpleString) or "b" in part.prefix.lower():
            return False
    return True


def _docstring_of(body: Sequence[cst.CSTNode]) -> cst.CSTNode | None:
    """The docstring statement of a module or block body, if its first statement is one."""
    if not body:
        return None
    first = body[0]
    if isinstance(first, cst.SimpleStatementLine):
        first = first.body[0]
    return first if _is_docstring(first) else None


class _Collector(cst.CSTVisitor):
    """Find every edit whose position is on one of the wanted lines."""

    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, source: str, lines: Collection[int]) -> None:
        super().__init__()
        self.edits: list[_Edit] = []
        self._source = source
        self._lines = lines
        self._starts = [0, *(match.end() for match in _NEWLINE.finditer(source))]
        self._docstrings: set[int] = set()  # ids: equal text elsewhere is no docstring

    def _range(self, node: cst.CSTNode) -> CodeRange:
        where: object = self.get_metadata(PositionProvider, node)
        assert isinstance(where, CodeRange)
        return where

    def _span(self, node: cst.CSTNode) -> tuple[int, int]:
        where = self._range(node)
        return (
            self._starts[where.start.line - 1] + where.start.column,
            self._starts[where.end.line - 1] + where.end.column,
        )

    def _add(
        self, at: cst.CSTNode, operator: str, text: str, span: tuple[int, int] | None = None
    ) -> None:
        """Record an edit positioned at ``at``; it replaces ``span``, by default ``at``."""
        position = self._range(at).start
        if position.line in self._lines:
            start, end = span or self._span(at)
            self.edits.append(_Edit(position.line, position.column, operator, start, end, text))

    def _swap(self, node: cst.CSTNode) -> None:
        found = _OPERATORS.get(type(node))
        if found is not None:
            family, old, new = found
            self._add(node, f"{family}:{old}{_ARROW}{new}", new)

    def visit_Annotation(self, node: cst.Annotation) -> bool:
        return False

    def _remember_docstring(self, body: Sequence[cst.CSTNode]) -> None:
        found = _docstring_of(body)
        if found is not None:
            self._docstrings.add(id(found))

    def visit_Module(self, node: cst.Module) -> None:
        self._remember_docstring(node.body)

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self._remember_docstring(node.body.body)

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self._remember_docstring(node.body.body)

    def visit_BinaryOperation(self, node: cst.BinaryOperation) -> None:
        self._swap(node.operator)

    def visit_ComparisonTarget(self, node: cst.ComparisonTarget) -> None:
        self._swap(node.operator)

    def visit_BooleanOperation(self, node: cst.BooleanOperation) -> None:
        self._swap(node.operator)

    def visit_UnaryOperation(self, node: cst.UnaryOperation) -> None:
        if isinstance(node.operator, cst.Not):
            start = self._span(node.operator)[0]
            after = _AFTER_NOT.match(self._source, start + len("not"))
            end = after.end() if after else start + len("not")
            self._add(node.operator, f"bool:not{_ARROW}", "", (start, end))

    def visit_Name(self, node: cst.Name) -> None:
        if node.value in ("True", "False"):
            new = "False" if node.value == "True" else "True"
            self._add(node, f"bool:{node.value}{_ARROW}{new}", new)

    def visit_Integer(self, node: cst.Integer) -> None:
        try:
            value = int(node.value, 0)
            new = "1" if value == 0 else "0" if value == 1 else str(value + 1)
        except ValueError:  # more digits than Python will write in decimal
            return
        old = str(value) if value in (0, 1) else "n"
        shown = new if value in (0, 1) else "n+1"
        self._add(node, f"const:{old}{_ARROW}{shown}", new)

    def visit_SimpleString(self, node: cst.SimpleString) -> None:
        if node.value in ('""', "''"):
            quote = node.value[0]
            self._add(node, f'const:""{_ARROW}"XX"', f"{quote}XX{quote}")

    def visit_Expr(self, node: cst.Expr) -> bool:
        if id(node) in self._docstrings:
            return False
        if not isinstance(node.value, cst.Ellipsis):
            self._delete(node)
        return True

    def visit_Assign(self, node: cst.Assign) -> None:
        self._delete(node)

    def visit_AugAssign(self, node: cst.AugAssign) -> None:
        self._delete(node)

    def _delete(self, node: cst.CSTNode) -> None:
        self._add(node, f"del:stmt{_ARROW}pass", "pass")

    def visit_Return(self, node: cst.Return) -> None:
        value = node.value
        if value is None or (isinstance(value, cst.Name) and value.value == "None"):
            return
        # An expression's own range leaves out its own parentheses.
        parens = bool(value.lpar)
        start = self._span(value.lpar[0] if parens else value)[0]
        end = self._span(value.rpar[-1] if parens else value)[1]
        glued = start == self._span(node)[0] + len("return")
        self._add(node, f"ret:x{_ARROW}None", " None" if glued else "None", (start, end))


def _edits(source: str, lines: Collection[int]) -> list[_Edit]:
    """The edits of ``source`` on ``lines``, in order; none for source that does not parse."""
    if not lines:
        return []
    try:
        # First, because libcst can crash the interpreter on text that ast refuses.
        ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    try:
        module = cst.parse_module(source)
        if module.code != source:  # positions would not point into ``source``
            return []
        collector = _Collector(source, lines)
        MetadataWrapper(module, unsafe_skip_copy=True).visit(collector)
    except Exception:  # noqa: BLE001 - libcst fails in several ways on source it cannot hold
        return []
    return sorted(collector.edits)


def _mutants(source: str, file: str, lines: Collection[int]) -> Iterator[Mutant]:
    """Build mutants one at a time, so that a caller who stops early pays for no more."""
    for edit in _edits(source, lines):
        text = source[: edit.start] + edit.text + source[edit.end :]
        try:
            compile(text, file, "exec", dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        yield Mutant(file, edit.line, edit.column, edit.operator, text)


def generate(source: str, file: str, lines: Collection[int]) -> list[Mutant]:
    return list(_mutants(source, file, lines))


def candidates(
    head_tree: Path, hunks: Mapping[str, Sequence[Hunk]], src: Sequence[str]
) -> list[Mutant]:
    found: list[Mutant] = []
    for file in sorted(set(hunks).intersection(source_files(head_tree, src))):
        try:
            # Bytes, not read_text: line endings must reach the mutant unchanged.
            source = treefs.read_bytes(head_tree, file).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for mutant in _mutants(source, file, changed_lines(hunks[file])):
            found.append(mutant)
            if len(found) >= MAX_CANDIDATES:
                return found
    return found


def sample(mutants: Sequence[Mutant], max_mutants: int, seed: int) -> list[Mutant]:
    if max_mutants <= 0:
        return []
    if len(mutants) <= max_mutants:
        return list(mutants)
    picked = random.Random(seed).sample(range(len(mutants)), max_mutants)
    return [mutants[position] for position in sorted(picked)]
