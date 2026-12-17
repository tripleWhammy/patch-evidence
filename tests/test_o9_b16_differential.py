"""Bead B16, the host side of `differential.behaviour`."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import pytest

from patch_evidence import cli
from patch_evidence.adapters.base import Unit
from patch_evidence.adapters.python import differential
from patch_evidence.adapters.python.differential import Signature
from patch_evidence.config import Budget, Config
from patch_evidence.sandbox import LocalSandbox, RunResult
from tests.o9_support import FakeSandbox, make_ctx, make_repo, make_trees

ABS = "def f(x: int) -> int:\n    return abs(x)\n"
IDENTITY = "def f(x: int) -> int:\n    return x\n"
SMALL = Config(budget=Budget(max_examples=20, per_call_timeout_s=0.5))

SOURCE = """
import typing


def add(a: int, b: "int" = 0) -> int:
    return a + b


def loose(a, b: int):
    return a


def stars(a: int, *rest: int, key: str = "k", **extra: object) -> None:
    return None


def posonly(a: int, /, b: dict[str, int], *, c: bool) -> list[int]:
    return []


async def fetch(url: str) -> bytes:
    return b""


def twice(a: int) -> int:
    return a


def twice(a: float, b: float) -> float:
    return a


class Parser:
    def __init__(self, strict: bool, limit: int = 3) -> None:
        self.strict = strict

    def parse(self, text: str) -> list[str]:
        return []

    @staticmethod
    def join(parts: list[str], sep: str) -> str:
        return sep.join(parts)

    @classmethod
    def make(cls, strict: bool) -> "Parser":
        return cls(strict)

    class Inner:
        def deep(self, x: int) -> int:
            return x


class Plain:
    def size(self) -> int:
        return 0


class Loose:
    def __init__(self, a, b: int = 0):
        self.a = a

    def get(self, key: str) -> str:
        return key


def outer(x: int) -> int:
    def inner(y: int) -> int:
        return y

    return x


if typing.TYPE_CHECKING:

    def conditional(x: int) -> int:
        return x
"""
PARSER_INIT = (("strict", "bool"), ("limit", "int"))
SIGNATURES: dict[str, Signature | None] = {
    "add": Signature((("a", "int"), ("b", '"int"')), "int"),
    "loose": Signature((("a", None), ("b", "int")), None),
    "stars": Signature(
        (("a", "int"), ("*rest", "int"), ("key", "str"), ("**extra", "object")), "None"
    ),
    "posonly": Signature((("a", "int"), ("b", "dict[str, int]"), ("c", "bool")), "list[int]"),
    "fetch": Signature((("url", "str"),), "bytes"),
    "twice": Signature((("a", "float"), ("b", "float")), "float"),
    "Parser.parse": Signature((("text", "str"),), "list[str]", PARSER_INIT),
    "Parser.join": Signature((("parts", "list[str]"), ("sep", "str")), "str", PARSER_INIT),
    "Parser.make": Signature((("strict", "bool"),), '"Parser"', PARSER_INIT),
    "Plain.size": Signature((), "int", ()),
    "Loose.get": Signature((("key", "str"),), "str", (("a", None), ("b", "int"))),
    "missing": None,
    "Parser": None,
    "Parser.missing": None,
    "Missing.parse": None,
    "inner": None,
    "outer.inner": None,
    "Inner.deep": None,
    "Parser.Inner.deep": None,
    "conditional": None,
    "": None,
}


@pytest.mark.parametrize("name", list(SIGNATURES), ids=[name or "empty" for name in SIGNATURES])
def test_o9_b16_signature_of_reads_names_and_annotation_text(name: str) -> None:
    assert differential.signature_of(SOURCE, name) == SIGNATURES[name]
    assert differential.signature_of(SOURCE, "add") is not None  # not everything is None
    compile(SOURCE, "calc.py", "exec")


def test_o9_b16_signature_of_source_that_does_not_parse_is_none() -> None:
    for source in ("def f(:\n    pass\n", "def f(x: int) -> int:\nreturn x\n", "", "\x00"):
        assert differential.signature_of(source, "f") is None
    assert differential.signature_of("def f(x: int) -> int:\n    return x\n", "f") == Signature(
        (("x", "int"),), "int"
    )
    # Run in a child: handing deeply nested text to libcst kills the interpreter.
    code = (
        "from patch_evidence.adapters.python import differential\n"
        "deep = 'def f(x: int) -> int:\\n    return ' + '(' * 5000 + '\\n'\n"
        "print(differential.signature_of(deep, 'f'))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert (done.returncode, done.stdout.strip()) == (0, "None"), done.stderr[-500:]


def _sig(
    *params: tuple[str, str | None], init: Any = None, returns: str | None = "int"
) -> Signature:
    return Signature(tuple(params), returns, init)


A_INT = ("a", "int")
B_INT = ("b", "int")
REASONS: list[tuple[str, Signature | None, Signature | None, str | None]] = [
    ("same", _sig(A_INT), _sig(A_INT), None),
    ("no-parameters", _sig(), _sig(), None),
    ("return-may-change", _sig(A_INT, returns="int"), _sig(A_INT, returns=None), None),
    ("new-on-head", None, _sig(A_INT), "missing_on_base"),
    ("new-and-untyped", None, _sig(("a", None)), "missing_on_base"),
    ("neither", None, None, "missing_on_base"),
    ("gone-on-head", _sig(A_INT), None, "missing_on_head"),
    ("type-changed", _sig(A_INT), _sig(("a", "float")), "signature_changed"),
    ("renamed", _sig(A_INT), _sig(("x", "int")), "signature_changed"),
    ("reordered", _sig(A_INT, B_INT), _sig(B_INT, A_INT), "signature_changed"),
    ("added", _sig(A_INT), _sig(A_INT, B_INT), "signature_changed"),
    ("hint-added", _sig(("a", None)), _sig(A_INT), "signature_changed"),
    ("no-hints", _sig(("a", None)), _sig(("a", None)), "untyped"),
    ("one-hint-missing", _sig(A_INT, ("b", None)), _sig(A_INT, ("b", None)), "untyped"),
    ("star-args", _sig(A_INT, ("*rest", "int")), _sig(A_INT, ("*rest", "int")), "untyped"),
    ("star-kwargs", _sig(("**kw", "object")), _sig(("**kw", "object")), "untyped"),
    ("method", _sig(A_INT, init=(B_INT,)), _sig(A_INT, init=(B_INT,)), None),
    ("method-no-init", _sig(A_INT, init=()), _sig(A_INT, init=()), None),
    ("init-untyped", _sig(A_INT, init=(("b", None),)), _sig(A_INT, init=(("b", None),)), "untyped"),
    ("init-changed", _sig(A_INT, init=(B_INT,)), _sig(A_INT, init=()), "signature_changed"),
]


@pytest.mark.parametrize(
    ("base", "head", "reason"), [row[1:] for row in REASONS], ids=[row[0] for row in REASONS]
)
def test_o9_b16_skip_reason(
    base: Signature | None, head: Signature | None, reason: str | None
) -> None:
    assert differential.skip_reason(base, head) == reason
    assert differential.skip_reason(_sig(A_INT), _sig(A_INT, returns="str")) is None


def _unit(
    name: str = "f", file: str = "calc.py", module: str = "calc", public: bool = True
) -> Unit:
    kind: Literal["function", "method"] = "method" if "." in name else "function"
    return Unit(file=file, module=module, name=name, kind=kind, start=1, end=2, public=public)


def _skipped(name: str, reason: str) -> dict[str, object]:
    return {"name": name, "outcome": "skipped", "diverged": False, "examples": [], "reason": reason}


LOOSE_CLASS = "class Box:\n    def __init__(self, size):\n        self.size = size\n\n"
GROW = "    def grow(self, n: int) -> int:\n        return self.size {sign} n\n"
SKIPS: dict[str, tuple[dict[str, str], dict[str, str], str, str]] = {
    "untyped": (
        {"calc.py": "def f(a):\n    return a * 2\n"},
        {"calc.py": "def f(a):\n    return a + a\n"},
        "f",
        "untyped",
    ),
    "signature_changed": (
        {"calc.py": IDENTITY},
        {"calc.py": "def f(x: int, y: int = 0) -> int:\n    return x + y\n"},
        "f",
        "signature_changed",
    ),
    "new-function": ({"calc.py": "LIMIT = 3\n"}, {"calc.py": IDENTITY}, "f", "missing_on_base"),
    "new-file": ({"other.py": "LIMIT = 3\n"}, {"calc.py": IDENTITY}, "f", "missing_on_base"),
    "not-on-head": ({"calc.py": IDENTITY}, {"calc.py": "LIMIT = 3\n"}, "f", "missing_on_head"),
    "untyped-constructor": (
        {"calc.py": LOOSE_CLASS + GROW.format(sign="+")},
        {"calc.py": LOOSE_CLASS + GROW.format(sign="-")},
        "Box.grow",
        "untyped",
    ),
}


@pytest.mark.parametrize("case", sorted(SKIPS))
def test_o9_b16_compare_unit_decides_skips_from_source_without_a_process(
    tmp_path: Path, case: str
) -> None:
    base, head, name, reason = SKIPS[case]
    base_tree, head_tree = make_trees(tmp_path, base, head)
    sandbox = FakeSandbox()
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    assert differential.compare_unit(ctx, _unit(name)) == _skipped(f"calc.{name}", reason)
    assert sandbox.calls == []
    assert sandbox.events == []


def _answer(result: object, returncode: int = 0) -> RunResult:
    return RunResult(returncode=returncode, stdout=json.dumps(result) + "\n", stderr="")


EXAMPLE = {"input": "x=-1", "base": "1", "head": "-1"}
DIVERGED = {"outcome": "diverged", "examples": [EXAMPLE]}


@pytest.mark.parametrize(
    ("file", "module", "root"),
    [
        ("calc.py", "calc", ""),
        ("src/pkg/calc.py", "pkg.calc", "src"),
        ("lib/pkg/__init__.py", "pkg", "lib"),
    ],
    ids=["flat", "src-layout", "package"],
)
def test_o9_b16_compare_unit_starts_one_worker_in_the_sandbox(
    tmp_path: Path, file: str, module: str, root: str
) -> None:
    base_tree, head_tree = make_trees(tmp_path, {file: ABS}, {file: IDENTITY})
    sandbox = FakeSandbox([_answer(DIVERGED)])
    ctx = make_ctx(base_tree, head_tree, config=SMALL, sandbox=sandbox, seed=7)
    result = differential.compare_unit(ctx, _unit(file=file, module=module))
    assert result == {
        "name": f"{module}.f",
        "outcome": "diverged",
        "diverged": True,
        "examples": [EXAMPLE],
    }
    (call,) = sandbox.calls
    argv: list[str] = call["argv"]
    assert argv[:3] == [sys.executable, "-m", differential.WORKER]
    flags = dict(zip(argv[3::2], argv[4::2], strict=True))
    assert Path(flags.pop("--base-root")) == base_tree / root
    assert Path(flags.pop("--head-root")) == head_tree / root
    assert float(flags.pop("--per-call-timeout")) == 0.5
    assert flags == {
        "--module": module,
        "--name": "f",
        "--max-examples": "20",
        "--seed": "7",
        "--max-reported": "3",
    }
    assert call["cwd"] == head_tree
    assert call["timeout"] == 20 * 0.5 * 2 + 30


LONG = "y" * 2000
MANY = [{"input": f"x={n}", "base": LONG, "head": "0", "extra": n} for n in range(5)]
CUT = "y" * 499 + "\u2026"
UNTRUSTED: dict[str, tuple[RunResult, dict[str, object]]] = {
    "same": (
        _answer({"outcome": "same", "examples": [], "note": "ignored"}),
        {"name": "calc.f", "outcome": "same", "diverged": False, "examples": []},
    ),
    "too-many-and-too-long": (
        _answer({"outcome": "diverged", "examples": MANY}),
        {
            "name": "calc.f",
            "outcome": "diverged",
            "diverged": True,
            "examples": [{"input": f"x={n}", "base": CUT, "head": "0"} for n in range(3)],
        },
    ),
    "no_strategy": (
        _answer({"outcome": "skipped", "examples": [], "reason": "no_strategy"}),
        _skipped("calc.f", "no_strategy"),
    ),
    "unpicklable": (
        _answer({"outcome": "skipped", "examples": [], "reason": "unpicklable"}),
        _skipped("calc.f", "unpicklable"),
    ),
    "import_failed": (
        _answer({"outcome": "skipped", "examples": [], "reason": "import_failed"}),
        _skipped("calc.f", "import_failed"),
    ),
    "timeout": (
        RunResult(returncode=None, stdout="", stderr="", timed_out=True),
        _skipped("calc.f", "timeout"),
    ),
    "exit-1": (_answer(DIVERGED, returncode=1), _skipped("calc.f", "worker_failed")),
    "killed": (RunResult(returncode=-9, stdout="", stderr=""), _skipped("calc.f", "worker_failed")),
    "silent": (RunResult(returncode=0, stdout="", stderr=""), _skipped("calc.f", "worker_failed")),
    "not-json": (
        RunResult(returncode=0, stdout="Traceback (most recent call last):\n", stderr=""),
        _skipped("calc.f", "worker_failed"),
    ),
    "two-lines": (
        RunResult(returncode=0, stdout="hello\n" + json.dumps(DIVERGED) + "\n", stderr=""),
        _skipped("calc.f", "worker_failed"),
    ),
    "a-list": (_answer([DIVERGED]), _skipped("calc.f", "worker_failed")),
    "unknown-outcome": (
        _answer({"outcome": "fail", "examples": [EXAMPLE]}),
        _skipped("calc.f", "worker_failed"),
    ),
    "unknown-reason": (
        _answer({"outcome": "skipped", "examples": [], "reason": "<b>look here</b>"}),
        _skipped("calc.f", "worker_failed"),
    ),
    "diverged-without-examples": (
        _answer({"outcome": "diverged", "examples": []}),
        _skipped("calc.f", "worker_failed"),
    ),
    "example-not-text": (
        _answer({"outcome": "diverged", "examples": [{"input": "x=1", "base": 1, "head": "2"}]}),
        _skipped("calc.f", "worker_failed"),
    ),
    "example-key-missing": (
        _answer({"outcome": "diverged", "examples": [{"input": "x=1", "base": "1"}]}),
        _skipped("calc.f", "worker_failed"),
    ),
    "examples-not-a-list": (
        _answer({"outcome": "diverged", "examples": "x=1"}),
        _skipped("calc.f", "worker_failed"),
    ),
}


@pytest.mark.parametrize("case", list(UNTRUSTED))
def test_o9_b16_compare_unit_checks_what_the_worker_printed(tmp_path: Path, case: str) -> None:
    answer, expected = UNTRUSTED[case]
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": ABS}, {"calc.py": IDENTITY})
    sandbox = FakeSandbox([answer])
    ctx = make_ctx(base_tree, head_tree, config=SMALL, sandbox=sandbox)
    assert differential.compare_unit(ctx, _unit()) == expected
    assert len(sandbox.calls) == 1


def _entry(name: str, outcome: str, reason: str | None = None) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": name,
        "outcome": outcome,
        "diverged": outcome == "diverged",
        "examples": [EXAMPLE] if outcome == "diverged" else [],
    }
    if reason is not None:
        entry["reason"] = reason
    return entry


@pytest.mark.parametrize(
    ("outcomes", "status", "reason", "counts"),
    [
        ([], "skipped", "no changed public units", (0, 0, 0)),
        (["skipped", "skipped"], "skipped", "no comparable units", (0, 0, 2)),
        (["same"], "pass", None, (1, 0, 0)),
        (["same", "skipped", "same"], "pass", None, (2, 0, 1)),
        (["diverged"], "warn", None, (1, 1, 0)),
        (["same", "diverged", "skipped", "diverged"], "warn", None, (3, 2, 1)),
    ],
)
def test_o9_b16_summarise(
    outcomes: list[str], status: str, reason: str | None, counts: tuple[int, int, int]
) -> None:
    units = [
        _entry(f"calc.f{n}", outcome, "untyped" if outcome == "skipped" else None)
        for n, outcome in enumerate(outcomes)
    ]
    result = differential.summarise(units)
    assert (result.id, result.status) == ("differential.behaviour", status)
    expected: dict[str, object] = {
        "compared": counts[0],
        "diverged": counts[1],
        "skipped": counts[2],
        "units": units,
    }
    if reason is not None:
        expected["reason"] = reason
    assert result.evidence == expected
    assert "fail_on" not in result.evidence


def test_o9_b16_stage_needs_the_units_of_the_diff_stage(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": ABS}, {"calc.py": IDENTITY})
    sandbox = FakeSandbox()
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    result = differential.stage(ctx)
    assert (result.id, result.status) == ("differential.behaviour", "skipped")
    assert result.evidence["reason"] == "diff stage did not run"
    ctx.shared.units = []
    result = differential.stage(ctx)
    assert result.status == "skipped"
    assert result.evidence["reason"] == "no changed public units"
    assert result.evidence["units"] == []
    assert sandbox.calls == []


FOUR = "".join(f"def f{n}(x: int) -> int:\n    return x + {n}\n\n\n" for n in range(4))


def _four_units() -> list[Unit]:
    units = [_unit(f"f{n}") for n in range(4)]
    return [units[0], _unit("_helper", public=False), *units[1:]]


def test_o9_b16_stage_compares_public_units_in_order(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(
        tmp_path,
        {"calc.py": FOUR},
        {"calc.py": FOUR + "def _helper(x: int) -> int:\n    return x\n"},
    )

    def worker(argv: Sequence[str]) -> RunResult:
        name = argv[argv.index("--name") + 1]
        return _answer(DIVERGED if name == "f2" else {"outcome": "same", "examples": []})

    sandbox = FakeSandbox(worker)
    ctx = make_ctx(base_tree, head_tree, config=SMALL, sandbox=sandbox)
    ctx.shared.units = _four_units()
    result = differential.stage(ctx)
    assert result.status == "warn"
    units = result.evidence["units"]
    assert isinstance(units, list)
    assert [(u["name"], u["outcome"]) for u in units] == [
        ("calc.f0", "same"),
        ("calc.f1", "same"),
        ("calc.f2", "diverged"),
        ("calc.f3", "same"),
    ]
    assert [result.evidence[key] for key in ("compared", "diverged", "skipped")] == [4, 1, 0]
    assert "truncated" not in result.evidence
    names = [call["argv"][call["argv"].index("--name") + 1] for call in sandbox.calls]
    assert names == ["f0", "f1", "f2", "f3"]  # the private helper never reaches the worker


def test_o9_b16_stage_stops_when_the_budget_is_spent(tmp_path: Path) -> None:
    base_tree, head_tree = make_trees(tmp_path, {"calc.py": FOUR}, {"calc.py": FOUR + "\n"})
    now = [0.0]

    def worker(_: Sequence[str]) -> RunResult:
        now[0] += 60.0
        return _answer({"outcome": "same", "examples": []})

    sandbox = FakeSandbox(worker)
    ctx = make_ctx(
        base_tree, head_tree, config=SMALL, sandbox=sandbox, deadline=100.0, clock=lambda: now[0]
    )
    ctx.shared.units = _four_units()
    result = differential.stage(ctx)
    assert result.status == "pass"
    units = result.evidence["units"]
    assert isinstance(units, list)
    assert [u["name"] for u in units] == ["calc.f0", "calc.f1"]
    assert (result.evidence["truncated"], result.evidence["reason"]) == (True, "budget")
    assert result.evidence["compared"] == 2
    # The worker may take 20 x 0.5 s x 2 + 30 s, but never longer than the time that is left.
    assert [call["timeout"] for call in sandbox.calls] == [50.0, 40.0]


def test_o9_b16_compare_unit_with_the_real_worker(tmp_path: Path) -> None:
    files = {"src/pkg/__init__.py": "", "src/pkg/calc.py": ABS}
    base_tree, head_tree = make_trees(tmp_path, files, {"src/pkg/calc.py": IDENTITY})
    ctx = make_ctx(base_tree, head_tree, config=SMALL, sandbox=LocalSandbox(), seed=7)
    result = differential.compare_unit(ctx, _unit(file="src/pkg/calc.py", module="pkg.calc"))
    assert result["name"] == "pkg.calc.f"
    assert (result["outcome"], result["diverged"]) == ("diverged", True)
    examples = result["examples"]
    assert isinstance(examples, list)
    assert examples[0] == EXAMPLE
    assert 1 <= len(examples) <= differential.MAX_EXAMPLES_REPORTED == 3
    assert (head_tree / "src/pkg/calc.py").read_text(encoding="utf-8") == IDENTITY


def _run(repo: Path, out: Path) -> tuple[int, dict[str, Any]]:
    code = cli.main(
        ["run", "--path", str(repo), "--base", "main", "--head", "pr", "--out", str(out)]
        + ["--seed", "7", "--stages", "diff,differential", "--sandbox", "none"]
    )
    return code, json.loads((out / "evidence.json").read_text(encoding="utf-8"))


def _differential(report: dict[str, Any]) -> dict[str, Any]:
    (check,) = [c for c in report["checks"] if c["id"] == "differential.behaviour"]
    return check


def test_o9_ac09_a_typed_function_that_returns_another_value_is_a_behaviour_change(
    tmp_path: Path,
) -> None:
    rules = "budget:\n  differential:\n    max_examples: 30\n"
    base = "def clamp(x: int) -> int:\n    return abs(x)\n"
    head = "def clamp(x: int) -> int:\n    return x\n"
    repo = make_repo(tmp_path, {"calc.py": base, ".patch-evidence.yml": rules}, {"calc.py": head})
    code, report = _run(repo, tmp_path / "out")
    assert code == 0
    check = _differential(report)
    assert check["status"] == "warn"
    assert "fail_on" not in check["evidence"]
    assert [check["evidence"][key] for key in ("compared", "diverged", "skipped")] == [1, 1, 0]
    (unit,) = check["evidence"]["units"]
    assert (unit["name"], unit["outcome"], unit["diverged"]) == ("calc.clamp", "diverged", True)
    assert 1 <= len(unit["examples"]) <= 3
    for example in unit["examples"]:
        assert set(example) == {"input", "base", "head"}
        assert example["base"] != example["head"]
    assert unit["examples"][0] == {"input": "x=-1", "base": "1", "head": "-1"}
    assert report["summary"]["status"] == "warn"
    assert "behaviour changes: 1" in report["summary"]["headline"].lower()


def test_o9_ac10_a_function_without_hints_is_skipped_as_untyped_and_starts_no_process(
    tmp_path: Path,
) -> None:
    base = {"calc.py": "def twice(a):\n    return a * 2\n"}
    head = {"calc.py": "def twice(a):\n    return a + a\n"}
    code, report = _run(make_repo(tmp_path / "cli", base, head), tmp_path / "out")
    assert code == 0
    check = _differential(report)
    assert check["status"] == "skipped"
    assert check["evidence"]["units"] == [_skipped("calc.twice", "untyped")]
    assert [check["evidence"][key] for key in ("compared", "diverged", "skipped")] == [0, 0, 1]
    # The same change at stage level, with a sandbox that records every process it is asked for.
    base_tree, head_tree = make_trees(tmp_path / "trees", base, head)
    sandbox = FakeSandbox()
    ctx = make_ctx(base_tree, head_tree, sandbox=sandbox)
    ctx.shared.units = [_unit("twice")]
    result = differential.stage(ctx)
    assert result.status == "skipped"
    assert result.evidence["reason"] == "no comparable units"
    assert result.evidence["units"] == [_skipped("calc.twice", "untyped")]
    assert sandbox.calls == []
