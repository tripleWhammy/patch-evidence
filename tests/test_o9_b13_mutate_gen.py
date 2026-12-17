"""Bead B13, mutant generation."""

from __future__ import annotations

import random
import subprocess
import sys
from pathlib import Path

import pytest

from patch_evidence.adapters.python import mutate
from patch_evidence.adapters.python.mutate import Mutant
from patch_evidence.workspace import Hunk
from tests.o9_support import write_files

HEADER = "def f(a, b, xs):\n"
EVERY_LINE = range(1, 1000)


def _body(line: str) -> str:
    return f"{HEADER}    {line}\n"


def _line(text: str, number: int) -> str:
    return text.split("\n")[number - 1]


# (statement, [(column, operator, the statement after the mutation)]). The statement sits on
# line 2 behind four spaces, so a column here is the column in the file minus 4.
TABLE: list[tuple[str, list[tuple[int, str, str]]]] = [
    ("return a + b", [(0, "ret:x→None", "return None"), (9, "arith:+→-", "return a - b")]),
    ("return a - b", [(0, "ret:x→None", "return None"), (9, "arith:-→+", "return a + b")]),
    ("return a * b", [(0, "ret:x→None", "return None"), (9, "arith:*→/", "return a / b")]),
    ("return a / b", [(0, "ret:x→None", "return None"), (9, "arith:/→*", "return a * b")]),
    ("return a // b", [(0, "ret:x→None", "return None"), (9, "arith://→/", "return a / b")]),
    ("return a % b", [(0, "ret:x→None", "return None"), (9, "arith:%→*", "return a * b")]),
    ("return a < b", [(0, "ret:x→None", "return None"), (9, "cmp:<→<=", "return a <= b")]),
    ("return a <= b", [(0, "ret:x→None", "return None"), (9, "cmp:<=→<", "return a < b")]),
    ("return a > b", [(0, "ret:x→None", "return None"), (9, "cmp:>→>=", "return a >= b")]),
    ("return a >= b", [(0, "ret:x→None", "return None"), (9, "cmp:>=→>", "return a > b")]),
    ("return a == b", [(0, "ret:x→None", "return None"), (9, "cmp:==→!=", "return a != b")]),
    ("return a != b", [(0, "ret:x→None", "return None"), (9, "cmp:!=→==", "return a == b")]),
    (
        "return a is b",
        [(0, "ret:x→None", "return None"), (9, "cmp:is→is not", "return a is not b")],
    ),
    (
        "return a is not b",
        [(0, "ret:x→None", "return None"), (9, "cmp:is not→is", "return a is b")],
    ),
    (
        "return a in xs",
        [(0, "ret:x→None", "return None"), (9, "cmp:in→not in", "return a not in xs")],
    ),
    (
        "return a not in xs",
        [(0, "ret:x→None", "return None"), (9, "cmp:not in→in", "return a in xs")],
    ),
    ("return a and b", [(0, "ret:x→None", "return None"), (9, "bool:and→or", "return a or b")]),
    ("return a or b", [(0, "ret:x→None", "return None"), (9, "bool:or→and", "return a and b")]),
    ("return not a", [(0, "ret:x→None", "return None"), (7, "bool:not→", "return a")]),
    ("return True", [(0, "ret:x→None", "return None"), (7, "bool:True→False", "return False")]),
    ("return False", [(0, "ret:x→None", "return None"), (7, "bool:False→True", "return True")]),
    ("return 0", [(0, "ret:x→None", "return None"), (7, "const:0→1", "return 1")]),
    ("return 1", [(0, "ret:x→None", "return None"), (7, "const:1→0", "return 0")]),
    ("return 41", [(0, "ret:x→None", "return None"), (7, "const:n→n+1", "return 42")]),
    ("return 0x10", [(0, "ret:x→None", "return None"), (7, "const:n→n+1", "return 17")]),
    ("return 1_000", [(0, "ret:x→None", "return None"), (7, "const:n→n+1", "return 1001")]),
    ("return -5", [(0, "ret:x→None", "return None"), (8, "const:n→n+1", "return -6")]),
    ('return ""', [(0, "ret:x→None", "return None"), (7, 'const:""→"XX"', 'return "XX"')]),
    ("return ''", [(0, "ret:x→None", "return None"), (7, 'const:""→"XX"', "return 'XX'")]),
    ("return(a)", [(0, "ret:x→None", "return None")]),
    ("return (a, b)", [(0, "ret:x→None", "return None")]),
    ("return", []),
    ("return None", []),
    ("a = b", [(0, "del:stmt→pass", "pass")]),
    ("a += b", [(0, "del:stmt→pass", "pass")]),
    ("xs.append(a)", [(0, "del:stmt→pass", "pass")]),
    (
        "a = b; xs.sort()",
        [(0, "del:stmt→pass", "pass; xs.sort()"), (7, "del:stmt→pass", "a = b; pass")],
    ),
    ("if a: b = 2", [(6, "del:stmt→pass", "if a: pass"), (10, "const:n→n+1", "if a: b = 3")]),
    (
        "if a < b < 3: pass",
        [
            (5, "cmp:<→<=", "if a <= b < 3: pass"),
            (9, "cmp:<→<=", "if a < b <= 3: pass"),
            (11, "const:n→n+1", "if a < b < 4: pass"),
        ],
    ),
    (
        "return a + b + 1",
        [
            (0, "ret:x→None", "return None"),
            (9, "arith:+→-", "return a - b + 1"),
            (13, "arith:+→-", "return a + b - 1"),
            (15, "const:1→0", "return a + b + 0"),
        ],
    ),
    (
        "return f'{a + 1}'",
        [
            (0, "ret:x→None", "return None"),
            (12, "arith:+→-", "return f'{a - 1}'"),
            (14, "const:1→0", "return f'{a + 0}'"),
        ],
    ),
    ("return -a", [(0, "ret:x→None", "return None")]),
    ("return a ** b", [(0, "ret:x→None", "return None")]),
    ("return a << b | a & b ^ a @ b", [(0, "ret:x→None", "return None")]),
    ("return 1.5 + 2j", [(0, "ret:x→None", "return None"), (11, "arith:+→-", "return 1.5 - 2j")]),
    ("return 'x', b'', r'', u'', ''''''", [(0, "ret:x→None", "return None")]),
    ("return [x for x in xs]", [(0, "ret:x→None", "return None")]),
    ("for a in xs: pass", []),
    ("raise ValueError(a)", []),
    ("import os", []),
    ("pass", []),
    ("assert a", []),
    ("del a", []),
    ("global g", []),
    ("...", []),
    ("a: int", []),
    ("a: int = 5", [(9, "const:n→n+1", "a: int = 6")]),
]


@pytest.mark.parametrize(("statement", "expected"), TABLE, ids=[row[0] for row in TABLE])
def test_o9_b13_operator_table(statement: str, expected: list[tuple[int, str, str]]) -> None:
    source = _body(statement)
    mutants = mutate.generate(source, "calc.py", {2})
    got = [(m.column - 4, m.operator, _line(m.source, 2)[4:]) for m in mutants]
    assert got == expected
    for mutant in mutants:
        assert (mutant.file, mutant.line) == ("calc.py", 2)
        assert mutant.operator.split(":", 1)[0] in mutate.FAMILIES
        assert mutant.source.startswith(HEADER)


SAMPLE = '''"""Module text: 0 and 1 stay."""

LIMIT = 10


def clamp(value: int, low: int = 0, high: int = LIMIT) -> int:
    """Keep value in [low, high]; not "" and not 0 < 1."""
    if value < low:
        return low
    if value > high or not high:
        return high
    return value * 1


class Box:
    "Class text, 1 + 1."

    size: int = 0

    def grow(self, step: int = 1) -> bool:
        self.size += step  # bigger
        return self.size >= 0
'''


def test_o9_b13_one_change_and_compiles() -> None:
    mutants = mutate.generate(SAMPLE, "src/pkg/box.py", EVERY_LINE)
    before = SAMPLE.split("\n")
    assert len(mutants) == 18
    for mutant in mutants:
        compile(mutant.source, "box.py", "exec")
        after = mutant.source.split("\n")
        assert len(after) == len(before)
        changed = [
            n + 1 for n, (old, new) in enumerate(zip(before, after, strict=True)) if old != new
        ]
        assert changed == [mutant.line]
        assert before[mutant.line - 1][: mutant.column] == after[mutant.line - 1][: mutant.column]
        assert mutant.file == "src/pkg/box.py"
    assert len({m.source for m in mutants}) == len(mutants)


def test_o9_b13_docstrings_and_annotations_untouched() -> None:
    source = (
        '"""Doc 0."""\n'
        "from typing import Literal\n"
        "\n"
        "\n"
        "class C:\n"
        '    ""\n'
        "    limit: Literal[0, 1] = 0\n"
        "\n"
        "    def m(self, a: Literal[1] = 5) -> Literal[2]:\n"
        '        ""\n'
        '        "a bare string is a statement, not a docstring"\n'
        "        ...\n"
        "        raise ValueError(1)\n"
    )
    mutants = mutate.generate(source, "c.py", EVERY_LINE)
    got = [(m.line, m.column, m.operator, _line(m.source, m.line)) for m in mutants]
    assert got == [
        (7, 27, "const:0→1", "    limit: Literal[0, 1] = 1"),
        (9, 32, "const:n→n+1", "    def m(self, a: Literal[1] = 6) -> Literal[2]:"),
        (11, 8, "del:stmt→pass", "        pass"),
        (13, 25, "const:1→0", "        raise ValueError(0)"),
    ]


def test_o9_b13_lines_filter() -> None:
    everything = mutate.generate(SAMPLE, "box.py", EVERY_LINE)
    assert {m.line for m in everything} == {3, 6, 8, 9, 10, 11, 12, 18, 20, 21, 22}
    picked = mutate.generate(SAMPLE, "box.py", frozenset({10, 21, 400}))
    assert picked == [m for m in everything if m.line in (10, 21)]
    assert [(m.line, m.column, m.operator) for m in picked] == [
        (10, 13, "cmp:>→>="),
        (10, 20, "bool:or→and"),
        (10, 23, "bool:not→"),
        (21, 8, "del:stmt→pass"),
    ]
    assert mutate.generate(SAMPLE, "box.py", frozenset()) == []
    assert mutate.generate(SAMPLE, "box.py", [1, 2, 4, 5, 7, 13, 14, 15, 16, 17, 19]) == []


def test_o9_b13_sorted_by_line_column_operator() -> None:
    mutants = mutate.generate(SAMPLE, "box.py", EVERY_LINE)
    keys = [(m.file, m.line, m.column, m.operator) for m in mutants]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)
    # `return value * 1` on line 12: the statement, then the operator token, then the literal.
    assert [(m.column, m.operator) for m in mutants if m.line == 12] == [
        (4, "ret:x→None"),
        (17, "arith:*→/"),
        (19, "const:1→0"),
    ]


def test_o9_b13_bytes_outside_the_change_are_kept() -> None:
    source = "def f(a,b):\r\n\tx=a<b  # keep  me\r\n\treturn   not  x\r\n"
    mutants = mutate.generate(source, "odd.py", EVERY_LINE)
    assert [(m.line, m.column, m.operator, m.source) for m in mutants] == [
        (2, 1, "del:stmt→pass", source.replace("x=a<b", "pass")),
        (2, 4, "cmp:<→<=", source.replace("a<b", "a<=b")),
        (3, 1, "ret:x→None", source.replace("return   not  x", "return   None")),
        (3, 10, "bool:not→", source.replace("not  x", "x")),
    ]


def test_o9_b13_multiline_statement_is_deleted_whole() -> None:
    source = "def f(g, a):\n    out = g(\n        a,\n        1,\n    )  # call\n    return out\n"
    deleted = "def f(g, a):\n    pass  # call\n    return out\n"
    assert [(m.line, m.operator, m.source) for m in mutate.generate(source, "m.py", {2})] == [
        (2, "del:stmt→pass", deleted)
    ]
    # A mutant belongs to the line its own first character is on, not to its statement's lines.
    assert [(m.line, m.operator) for m in mutate.generate(source, "m.py", {3, 4, 5})] == [
        (4, "const:1→0")
    ]


def test_o9_b13_mutant_that_does_not_compile_is_dropped() -> None:
    source = "def f(x):\n    match x:\n        case {2: a, 3: b}:\n            return a\n"
    # 2 -> 3 would repeat a key of the mapping pattern, which Python refuses to compile.
    mutants = mutate.generate(source, "m.py", {3})
    assert [(m.column, m.operator) for m in mutants] == [(20, "const:n→n+1")]
    assert _line(mutants[0].source, 3) == "        case {2: a, 4: b}:"
    with pytest.raises(SyntaxError):
        compile(source.replace("{2:", "{3:"), "m.py", "exec")


@pytest.mark.parametrize(
    "source",
    ["", "\n\n", "# only a comment\n", "def f(:\n    return 1\n", "x = (1\n", "return 1 +\n"],
    ids=["empty", "blank", "comment", "bad-def", "open-bracket", "dangling"],
)
def test_o9_b13_no_mutants_for_empty_or_unparsable_source(source: str) -> None:
    assert mutate.generate(source, "calc.py", EVERY_LINE) == []


def test_o9_b13_deeply_nested_source_gives_no_mutants() -> None:
    # Run in a child: handing this text to libcst kills the interpreter, which must not happen.
    code = (
        "from patch_evidence.adapters.python import mutate\n"
        "for text in ('(' * 5000, 'x = ' + '[' * 3000 + ']' * 3000 + '\\n'):\n"
        "    print(mutate.generate(text, 'deep.py', range(1, 9)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.split() == ["[]", "[]"]


def _twelve() -> list[Mutant]:
    source = HEADER + "    return a + b - 1 if a < b or a == b else a * b // 2 % 7\n"
    mutants = mutate.generate(source, "calc.py", {2})
    assert len(mutants) == 12
    return mutants


def test_o9_b13_sample_is_seeded_and_keeps_order() -> None:
    mutants = _twelve()
    first = mutate.sample(mutants, 5, 7)
    assert first == mutate.sample(mutants, 5, 7)
    assert len(first) == 5
    positions = [mutants.index(m) for m in first]
    assert positions == sorted(random.Random(7).sample(range(12), 5))
    assert {tuple(mutants.index(m) for m in mutate.sample(mutants, 5, s)) for s in range(20)} != {
        tuple(positions)
    }


@pytest.mark.parametrize(("limit", "expected"), [(12, 12), (13, 12), (500, 12), (0, 0), (-1, 0)])
def test_o9_b13_sample_under_the_cap_or_no_cap(limit: int, expected: int) -> None:
    mutants = _twelve()
    for seed in (0, 7, 1337):
        assert mutate.sample(mutants, limit, seed) == mutants[:expected]
    assert mutate.sample([], limit, 7) == []
    assert mutate.sample(tuple(mutants), 1, 7) == [
        mutants[random.Random(7).sample(range(12), 1)[0]]
    ]


def test_o9_b13_candidates_only_changed_lines_of_source_files(tmp_path: Path) -> None:
    calc = "def low(a, b):\n    if a < b:\n        return a\n    return b\n\n\nSIZE = 3\n"
    write_files(
        tmp_path,
        {
            "calc.py": calc,
            "pkg/util.py": "def one():\n    return 1\n",
            "tests/test_calc.py": "def test_low():\n    assert 1 < 2\n",
            "test_top.py": "def test_top():\n    assert 1 < 2\n",
            "notes.txt": "1 < 2\n",
            "binary.py": "",
        },
    )
    (tmp_path / "binary.py").write_bytes(b"x = 1 < 2\n\xff\xfe\n")
    hunks = {
        "pkg/util.py": [Hunk(start=2, count=1)],
        "calc.py": [Hunk(start=2, count=1), Hunk(start=4, count=0), Hunk(start=7, count=1)],
        "tests/test_calc.py": [Hunk(start=1, count=2)],
        "test_top.py": [Hunk(start=1, count=2)],
        "notes.txt": [Hunk(start=1, count=1)],
        "binary.py": [Hunk(start=1, count=2)],
        "gone.py": [Hunk(start=1, count=1)],
    }
    got = mutate.candidates(tmp_path, hunks, (".",))
    assert [(m.file, m.line, m.column, m.operator) for m in got] == [
        ("calc.py", 2, 9, "cmp:<→<="),
        ("calc.py", 7, 0, "del:stmt→pass"),
        ("calc.py", 7, 7, "const:n→n+1"),
        ("pkg/util.py", 2, 4, "ret:x→None"),
        ("pkg/util.py", 2, 11, "const:1→0"),
    ]
    assert got[:3] == mutate.generate(calc, "calc.py", {2, 7})
    assert (tmp_path / "calc.py").read_text(encoding="utf-8") == calc
    assert [m.file for m in mutate.candidates(tmp_path, hunks, ("pkg",))] == ["pkg/util.py"] * 2
    assert mutate.candidates(tmp_path, {}, (".",)) == []


def test_o9_b13_candidates_stop_at_the_cap(tmp_path: Path) -> None:
    # 51 small files with 20 mutants each: 1,020 candidates, of which the first 1,000 are kept.
    text = "a = 0; b = 0; c = 0; d = 0; e = 0\n" * 2
    names = [f"m{n:02d}.py" for n in range(51)]
    write_files(tmp_path, dict.fromkeys(names, text))
    hunks = {name: [Hunk(start=1, count=2)] for name in reversed(names)}
    got = mutate.candidates(tmp_path, hunks, (".",))
    assert len(got) == 1000
    assert [m.file for m in got] == [name for name in names[:50] for _ in range(20)]
    assert [(m.line, m.column) for m in got[:3]] == [(1, 0), (1, 4), (1, 7)]
    assert (got[-1].line, got[-1].column, got[-1].operator) == (2, 32, "const:0→1")
