"""Bead B07, the adapter base and changed units."""

from __future__ import annotations

import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

from patch_evidence.adapters import python as python_adapter
from patch_evidence.adapters.base import Unit, get_adapter, module_name, source_files, time_left
from patch_evidence.adapters.python import tests as tests_stage_module
from patch_evidence.adapters.python import units
from patch_evidence.adapters.python.units import MAX_UNITS, changed_units, units_in
from patch_evidence.config import Config
from patch_evidence.workspace import Hunk
from tests.o9_support import FakeSandbox, make_ctx, make_trees, write_files

SHAPES = """\
import functools


def add(a, b):
    return a + b


@functools.cache
@traced
def cached(n):
    return n


async def fetch(url):
    return url


class Parser:
    limit = 3

    def parse(self, text):
        return text

    @staticmethod
    def make():
        return Parser()

    async def read(self):
        return None
"""

NOT_UNITS = """\
def outer():
    def inner():
        return 1

    class Local:
        def method(self):
            return 2

    return inner


class Outer:
    class Inner:
        def deep(self):
            return 3

    def top(self):
        helper = lambda x: x

        def nested():
            return 4

        return nested


if True:

    def conditional():
        return 5

else:

    def conditional():
        return 6


try:

    def tried():
        return 7

except Exception:
    pass

for _ in ():

    def looped():
        return 8


square = lambda x: x * x
"""

LINES = """\
def multi(a):
    total = [
        a,
        a,
    ]
    # a comment after the last statement

# a module comment
def one_liner(): return 1


@decorator(
    option=1,
)
def decorated():
    \"\"\"Only a docstring.\"\"\"
"""

EDITED = """\
LIMIT = 10


def add(a, b):
    # explain
    total = a + b
    return total


def twice(a):
    return a * 2


class Shape:
    sides = 4

    def area(self):
        return 1
"""

CALC_BASE = "def add(a, b):\n    return a - b\n\n\ndef twice(a):\n    return a * 2\n"
CALC_HEAD = (
    "def add(a, b):\n    return a + b\n\n\ndef twice(a):\n    return a * 2\n\n\n"
    "def _half(a):\n    return a / 2\n"
)
PARSER = (
    "class Parser:\n"
    "    def __init__(self, text: str) -> None:\n"
    "        self.text = text\n"
    "\n"
    "    def parse(self) -> list[str]:\n"
    "        return self.text.split()\n"
)
TEST_CALC = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"


def _names(found: list[Unit]) -> list[str]:
    return [unit.name for unit in found]


def test_o9_b07_time_left_is_the_deadline_minus_the_clock(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(tmp_path, {}, {})
    ticks = iter([40.0, 75.0, 130.0])
    ctx = make_ctx(
        base_tree, head_tree, sandbox=FakeSandbox(), deadline=100.0, clock=lambda: next(ticks)
    )

    assert time_left(ctx) == 60.0
    assert time_left(ctx) == 25.0
    assert time_left(ctx) == -30.0
    assert time_left(make_ctx(base_tree, head_tree, sandbox=FakeSandbox())) == math.inf


def test_o9_b07_source_files_are_python_files_that_are_not_tests_or_dot_paths(
    tmp_path: Path,
) -> None:
    tree = tmp_path / "tree"
    write_files(
        tree,
        {
            "calc.py": "x = 1\n",
            "testing.py": "x = 1\n",
            "pkg/__init__.py": "",
            "pkg/mod.py": "x = 1\n",
            "pkg/testsuite/x.py": "x = 1\n",
            "pkg/test_mod.py": "x = 1\n",
            "pkg/mod_test.py": "x = 1\n",
            "pkg/conftest.py": "x = 1\n",
            "conftest.py": "x = 1\n",
            "tests/helper.py": "x = 1\n",
            "pkg/tests/util.py": "x = 1\n",
            "test/thing.py": "x = 1\n",
            ".cache/x.py": "x = 1\n",
            ".patch-evidence-venv/lib/site.py": "x = 1\n",
            "pkg/__pycache__/mod.py": "x = 1\n",
            "pkg/.secret.py": "x = 1\n",
            "pkg/data.pyi": "x: int\n",
            "notes.txt": "x\n",
            "pkg/folder.py/inside.txt": "a folder named like a module\n",
        },
    )
    everything = ["calc.py", "pkg/__init__.py", "pkg/mod.py", "pkg/testsuite/x.py", "testing.py"]
    in_pkg = ["pkg/__init__.py", "pkg/mod.py", "pkg/testsuite/x.py"]

    assert source_files(tree, (".",)) == everything
    assert source_files(tree, ("pkg",)) == in_pkg
    assert source_files(tree, ("pkg/",)) == in_pkg
    assert source_files(tree, ("pkg", ".", "pkg/testsuite")) == everything
    assert source_files(tree, ("pkg/testsuite", "calc.py", "missing")) == ["pkg/testsuite/x.py"]
    assert source_files(tree, ("tests",)) == []
    assert source_files(tree, ()) == []


def test_o9_b07_source_files_never_follow_links_or_leave_the_tree(tmp_path: Path) -> None:
    tree, outside = tmp_path / "tree", tmp_path / "outside"
    write_files(tree, {"calc.py": "x = 1\n", "pkg/mod.py": "x = 1\n"})
    write_files(outside, {"leak.py": "secret = 1\n", "deep/more.py": "secret = 2\n"})
    os.symlink(outside, tree / "linked_folder")
    os.symlink(outside / "leak.py", tree / "linked_file.py")
    os.symlink(tree / "pkg", tree / "inner_folder")
    os.symlink(tree / "calc.py", tree / "pkg" / "alias.py")

    assert source_files(tree, (".",)) == ["calc.py", "pkg/mod.py"]
    assert source_files(tree, ("linked_folder",)) == []
    assert source_files(tree, ("inner_folder",)) == []
    assert source_files(tree, ("../outside",)) == []
    assert source_files(tree, ("pkg/../../outside",)) == []
    assert source_files(tree, (str(outside),)) == []


@pytest.mark.parametrize(
    ("file", "src", "expected"),
    [
        ("calc.py", (".",), "calc"),
        ("src/pkg/calc.py", (".",), "pkg.calc"),
        ("src/pkg/calc.py", ("src",), "pkg.calc"),
        ("src/pkg/calc.py", (".", "src"), "pkg.calc"),
        ("lib/a/b.py", ("lib",), "a.b"),
        ("lib/a/b.py", ("lib/",), "a.b"),
        ("a/b/c.py", ("a", "a/b"), "c"),
        ("a/b/c.py", ("a/b", "a"), "c"),
        ("library/x.py", ("lib",), "library.x"),
        ("tools/gen.py", ("src",), "tools.gen"),
        ("lib/src/x.py", ("lib",), "x"),
        ("pkg/__init__.py", (".",), "pkg"),
        ("src/pkg/sub/__init__.py", (".",), "pkg.sub"),
        ("__init__.py", (".",), "__init__"),
        ("pkg/sub/deep/mod.py", (".",), "pkg.sub.deep.mod"),
    ],
)
def test_o9_b07_module_name_strips_the_source_root(
    file: str, src: tuple[str, ...], expected: str
) -> None:
    assert module_name(file, src) == expected


def test_o9_b07_the_python_adapter_resolves_each_check_from_the_table() -> None:
    adapter = get_adapter("python")

    assert adapter.name == python_adapter.NAME == "python"
    assert adapter.version == python_adapter.VERSION
    assert adapter.check("diff.units") is units.stage
    assert adapter.check("tests.delta") is tests_stage_module.stage
    assert all(callable(adapter.check(check_id)) for check_id in python_adapter.CHECKS)
    assert adapter.check("properties.proposed") is None
    assert adapter.check("no.such.check") is None
    assert adapter.check("") is None


@pytest.mark.parametrize("language", ["javascript", "Python", "python ", ""])
def test_o9_b07_an_unknown_language_is_a_value_error_naming_it(language: str) -> None:
    with pytest.raises(ValueError) as caught:
        get_adapter(language)

    assert language in str(caught.value)


def test_o9_b07_units_are_functions_and_methods_with_their_lines() -> None:
    file, module = "src/pkg/shapes.py", "pkg.shapes"

    found = units_in(SHAPES, file, module)

    assert found == [
        Unit(file, module, "add", "function", 4, 5, True),
        Unit(file, module, "cached", "function", 8, 11, True),  # from its first decorator
        Unit(file, module, "fetch", "function", 14, 15, True),
        Unit(file, module, "Parser.parse", "method", 21, 22, True),
        Unit(file, module, "Parser.make", "method", 24, 26, True),
        Unit(file, module, "Parser.read", "method", 28, 29, True),
    ]


def test_o9_b07_nested_and_conditional_definitions_are_not_units() -> None:
    assert _names(units_in(NOT_UNITS, "odd.py", "odd")) == ["outer", "Outer.top"]


def test_o9_b07_a_unit_ends_on_the_last_line_of_its_last_statement() -> None:
    found = units_in(LINES, "lines.py", "lines")

    assert [(u.name, u.start, u.end) for u in found] == [
        ("multi", 1, 5),
        ("one_liner", 9, 9),
        ("decorated", 12, 16),
    ]


def test_o9_b07_a_name_part_with_a_leading_underscore_is_not_public() -> None:
    source = (
        "def add(): pass\n"
        "def _helper(): pass\n"
        "def __dunder__(): pass\n"
        "class Parser:\n"
        "    def parse(self): pass\n"
        "    def _private(self): pass\n"
        "    def __init__(self): pass\n"
        "class _Hidden:\n"
        "    def visible(self): pass\n"
        "def add(): pass\n"
    )

    found = units_in(source, "m.py", "m")

    assert [(u.name, u.public) for u in found] == [
        ("add", True),
        ("_helper", False),
        ("__dunder__", False),
        ("Parser.parse", True),
        ("Parser._private", False),
        ("Parser.__init__", False),
        ("_Hidden.visible", False),
        ("add", True),  # a second definition with the same name is a second unit
    ]


@pytest.mark.parametrize(
    "source",
    [
        "",
        "   \n\n",
        "# only a comment\n",
        "x = 1\n",
        "def broken(:\n    pass\n",
        "def f():\nreturn 1\n",
        "def f():\n    return (\n",
        "def f():\n    return 1\n\x00",
        "class C:\n",
        "def f():\n    return 1\n\n\n"
        + "".join("    " * n + "if x:\n" for n in range(150))
        + "    " * 150
        + "pass\n",
    ],
)
def test_o9_b07_source_without_units_or_that_does_not_parse_gives_nothing(source: str) -> None:
    assert units_in(source, "m.py", "m") == []
    assert changed_units(source, "m.py", "m", [Hunk(1, 10)]) == []


def test_o9_b07_deeply_nested_source_gives_nothing_and_the_process_survives(
    tmp_path: Path,
) -> None:
    # Run in a child: a parser that dies on this input would otherwise take the test run with it.
    code = (
        "from patch_evidence.adapters.python.units import changed_units, units_in\n"
        "from patch_evidence.workspace import Hunk\n"
        "source = 'def f():\\n    return ' + '(' * 5000 + '1' + ')' * 5000 + '\\n'\n"
        "print(units_in(source, 'm.py', 'm'), changed_units(source, 'm.py', 'm', [Hunk(1, 2)]))\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.strip() == "[] []"


@pytest.mark.parametrize(
    ("hunks", "expected"),
    [
        ([Hunk(5, 1)], ["add"]),  # only a comment inside the body
        ([Hunk(4, 1)], ["add"]),
        ([Hunk(7, 1)], ["add"]),
        ([Hunk(1, 1)], []),  # module level
        ([Hunk(8, 2)], []),  # blank lines between two functions
        ([Hunk(15, 1)], []),  # class body, outside every method
        ([Hunk(7, 4)], ["add", "twice"]),
        ([Hunk(1, 18)], ["add", "twice", "Shape.area"]),
        ([Hunk(6, 1), Hunk(7, 1)], ["add"]),
        ([Hunk(11, 1), Hunk(5, 1)], ["add", "twice"]),
        ([Hunk(5, 0)], ["add"]),  # lines removed inside the body
        ([Hunk(4, 0)], ["add"]),
        ([Hunk(7, 0)], []),  # removed right below the last line
        ([Hunk(3, 0)], []),  # removed right above the first line
        ([Hunk(0, 0)], []),
        ([Hunk(17, 0)], ["Shape.area"]),
        ([Hunk(18, 0)], []),
        ([Hunk(8, 2), Hunk(17, 0), Hunk(1, 1)], ["Shape.area"]),
        ([], []),
    ],
)
def test_o9_b07_changed_units_are_the_units_a_hunk_touches(
    hunks: list[Hunk], expected: list[str]
) -> None:
    found = changed_units(EDITED, "edited.py", "edited", hunks)

    assert _names(found) == expected
    assert all(unit in units_in(EDITED, "edited.py", "edited") for unit in found)


def test_o9_b07_a_file_of_two_thousand_functions_is_handled() -> None:
    source = "".join(f"def f{n}(a, b):\n    c = a + b\n    return c\n\n\n" for n in range(2000))

    found = units_in(source, "big.py", "big")
    touched = changed_units(source, "big.py", "big", [Hunk(2, 1), Hunk(5001, 3), Hunk(9997, 0)])

    assert len(found) == 2000
    assert found[0] == Unit("big.py", "big", "f0", "function", 1, 3, True)
    assert (found[1999].name, found[1999].start, found[1999].end) == ("f1999", 9996, 9998)
    assert [unit.start for unit in found] == sorted(unit.start for unit in found)
    assert _names(touched) == ["f0", "f1000", "f1999"]


def test_o9_b07_the_stage_lists_the_changed_units_of_changed_source_files(
    tmp_path: Path,
) -> None:
    base_tree, head_tree = make_trees(
        tmp_path,
        {
            "calc.py": CALC_BASE,
            "tests/test_calc.py": TEST_CALC,
            "old.py": "def gone():\n    pass\n",
        },
        {
            "calc.py": CALC_HEAD,
            "tests/test_calc.py": TEST_CALC + "\n\ndef test_more():\n    assert True\n",
            "pkg/parser.py": PARSER,
            "old.py": None,
            "README.md": "# calc\n",
        },
    )
    sandbox = FakeSandbox()
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    before = sorted(p.as_posix() for p in head_tree.rglob("*"))

    result = units.stage(ctx)

    assert result.id == "diff.units"
    assert result.status == "pass"
    assert result.evidence == {
        "files": 2,
        "units": [
            {"file": "calc.py", "name": "calc.add", "kind": "function", "lines": [1, 2]},
            {"file": "calc.py", "name": "calc._half", "kind": "function", "lines": [9, 10]},
            {
                "file": "pkg/parser.py",
                "name": "pkg.parser.Parser.__init__",
                "kind": "method",
                "lines": [2, 3],
            },
            {
                "file": "pkg/parser.py",
                "name": "pkg.parser.Parser.parse",
                "kind": "method",
                "lines": [5, 6],
            },
        ],
    }
    assert ctx.shared.units == [
        Unit("calc.py", "calc", "add", "function", 1, 2, True),
        Unit("calc.py", "calc", "_half", "function", 9, 10, False),
        Unit("pkg/parser.py", "pkg.parser", "Parser.__init__", "method", 2, 3, False),
        Unit("pkg/parser.py", "pkg.parser", "Parser.parse", "method", 5, 6, True),
    ]
    assert sandbox.calls == [] and sandbox.events == []
    assert sorted(p.as_posix() for p in head_tree.rglob("*")) == before


def test_o9_b07_the_stage_is_skipped_when_no_unit_changed(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(
        tmp_path,
        {
            "calc.py": "LIMIT = 1\n\n\n" + CALC_BASE,
            "tests/test_calc.py": TEST_CALC,
            "old.py": "def gone():\n    pass\n",
        },
        {
            "calc.py": "LIMIT = 2\n\n\n" + CALC_BASE,
            "tests/test_calc.py": TEST_CALC + "\n\ndef test_more():\n    assert True\n",
            "broken.py": "def broken(:\n    pass\n",
            "old.py": None,
        },
    )
    ctx = make_ctx(base_tree, head_tree, sandbox=FakeSandbox())
    assert ctx.shared.units is None

    result = units.stage(ctx)

    assert (result.id, result.status) == ("diff.units", "skipped")
    assert result.evidence == {"files": 2, "units": [], "reason": "no changed units"}
    assert ctx.shared.units == []

    nothing = make_ctx(base_tree, base_tree, sandbox=FakeSandbox())
    assert units.stage(nothing).evidence == {"files": 0, "units": [], "reason": "no changed units"}


def test_o9_b07_the_stage_honours_the_source_roots_of_the_config(tmp_path: Path) -> None:
    function = "def f(a):\n    return a\n"
    base_tree, head_tree = make_trees(
        tmp_path,
        {"lib/a/b.py": function},
        {
            "lib/a/b.py": function.replace("return a", "return a + 1"),
            "lib/tests/helper.py": function,
            "lib/conftest.py": function,
            "tools/gen.py": function,
        },
    )
    ctx = make_ctx(base_tree, head_tree, config=Config(src=("lib",)), sandbox=FakeSandbox())

    result = units.stage(ctx)

    assert result.status == "pass"
    assert result.evidence == {
        "files": 1,
        "units": [{"file": "lib/a/b.py", "name": "a.b.f", "kind": "function", "lines": [1, 2]}],
    }
    assert ctx.shared.units == [Unit("lib/a/b.py", "a.b", "f", "function", 1, 2, True)]


def test_o9_b07_the_stage_caps_the_listed_units_but_not_the_shared_ones(tmp_path: Path) -> None:
    many = "".join(f"def f{n}():\n    return {n}\n\n\n" for n in range(MAX_UNITS + 50))
    base_tree, head_tree = make_trees(tmp_path, {"keep.py": "x = 1\n"}, {"many.py": many})
    ctx = make_ctx(base_tree, head_tree, sandbox=FakeSandbox())

    result = units.stage(ctx)

    listed = result.evidence["units"]
    assert isinstance(listed, list)
    assert result.status == "pass"
    assert len(listed) == MAX_UNITS == 200
    assert listed[0] == {"file": "many.py", "name": "many.f0", "kind": "function", "lines": [1, 2]}
    assert listed[-1]["name"] == "many.f199"
    assert result.evidence["truncated"] is True
    assert result.evidence["files"] == 1
    assert ctx.shared.units is not None and len(ctx.shared.units) == MAX_UNITS + 50
