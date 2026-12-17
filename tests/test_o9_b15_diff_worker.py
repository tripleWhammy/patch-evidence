"""Bead B15, the in-sandbox differential worker."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from patch_evidence.adapters.python import diff_worker
from tests.o9_support import write_files

WORKER = "patch_evidence.adapters.python.diff_worker"
ABS = "def f(x: int) -> int:\n    return abs(x)\n"
IDENTITY = "def f(x: int) -> int:\n    return x\n"


def _spawn(tmp_path: Path, base: str, head: str, **flags: str) -> subprocess.CompletedProcess[str]:
    """Run the worker as the host does, over `base/calc.py` and `head/calc.py`."""
    write_files(tmp_path, {"base/calc.py": base, "head/calc.py": head, "cwd/keep": ""})
    options = {
        "base-root": str(tmp_path / "base"),
        "head-root": str(tmp_path / "head"),
        "module": "calc",
        "name": "f",
        "max-examples": "30",
        "per-call-timeout": "5",
        "seed": "7",
    }
    options.update({key.replace("_", "-"): value for key, value in flags.items()})
    argv = [sys.executable, "-m", WORKER]
    for key, value in options.items():
        argv += [f"--{key}", value]
    return subprocess.run(
        argv, cwd=tmp_path / "cwd", capture_output=True, text=True, timeout=180, check=False
    )


def _worker(tmp_path: Path, base: str, head: str, **flags: str) -> dict[str, Any]:
    done = _spawn(tmp_path, base, head, **flags)
    assert done.returncode == 0, done.stderr[-800:]
    lines = done.stdout.splitlines()
    assert len(lines) == 1, f"one JSON line expected on stdout, got {done.stdout!r}"
    result = json.loads(lines[0])
    assert isinstance(result, dict)
    return result


def _check_examples(result: dict[str, Any], most: int = 3) -> list[dict[str, str]]:
    assert result["outcome"] == "diverged"
    assert "reason" not in result
    examples = result["examples"]
    assert 1 <= len(examples) <= most
    for example in examples:
        assert set(example) == {"input", "base", "head"}
        assert all(isinstance(text, str) for text in example.values())
        assert example["base"] != example["head"]
    assert len({example["input"] for example in examples}) == len(examples)
    return examples


def test_o9_b15_a_changed_value_is_reported_with_the_smallest_input(tmp_path: Path) -> None:
    examples = _check_examples(_worker(tmp_path, ABS, IDENTITY))
    assert examples[0] == {"input": "x=-1", "base": "1", "head": "-1"}
    for example in examples:
        assert example["input"].startswith("x=-")
        assert example["base"] == example["head"].lstrip("-")


def test_o9_b15_equal_behaviour_is_same_and_stdout_stays_one_json_line(tmp_path: Path) -> None:
    # Same values and same exception type (the messages differ); both versions print.
    body = (
        "def f(x: int, flag: bool) -> int:\n"
        "    print('noise from the call')\n"
        "    if x == 0:\n"
        "        raise ValueError({message!r})\n"
        "    return {value}\n"
    )
    base = body.format(message="zero", value="x * 2 if flag else x")
    head = "print('noise at import')\n" + body.format(message="nil", value="x + x if flag else x")
    assert _worker(tmp_path, base, head) == {"outcome": "same", "examples": []}


@pytest.mark.parametrize(
    ("raised", "text"),
    [
        ("ValueError('negative')", "raises builtins.ValueError"),
        ("Negative(x)", "raises calc.Negative"),
    ],
    ids=["builtin", "own-class"],
)
def test_o9_b15_an_exception_is_compared_by_its_qualified_type(
    tmp_path: Path, raised: str, text: str
) -> None:
    head = (
        "class Negative(Exception):\n    pass\n\n\n"
        f"def f(x: int) -> int:\n    if x < 0:\n        raise {raised}\n    return x\n"
    )
    examples = _check_examples(_worker(tmp_path, IDENTITY, head))
    assert examples[0] == {"input": "x=-1", "base": "-1", "head": text}


def test_o9_b15_a_call_that_hangs_is_cut_off_and_reported_as_timeout(tmp_path: Path) -> None:
    base = "def f(x: bool) -> int:\n    return 0\n"
    head = "def f(x: bool) -> int:\n    while x:\n        pass\n    return 0\n"
    result = _worker(tmp_path, base, head, per_call_timeout="0.5")
    assert result == {
        "outcome": "diverged",
        "examples": [{"input": "x=True", "base": "0", "head": "timeout"}],
    }


OPAQUE = "class Opaque:\n    def __init__(self, a):\n        self.a = a\n\n\n"
CALLABLE = "from collections.abc import Callable\n\n\n"
CASES = {
    "unknown-hint": ("def f(x: 'Missing') -> int:\n    return {n}\n", "no_strategy"),
    "class-without-hints": (OPAQUE + "def f(x: Opaque) -> int:\n    return {n}\n", "no_strategy"),
    "function-argument": (
        CALLABLE + "def f(g: Callable[[int], int]) -> int:\n    return {n}\n",
        "unpicklable",
    ),
    "head-import-fails": ("raise RuntimeError('boom {n}')\n", "import_failed"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_o9_b15_units_it_cannot_drive_are_skipped_with_the_reason(
    tmp_path: Path, case: str
) -> None:
    template, reason = CASES[case]
    result = _worker(
        tmp_path,
        IDENTITY if case == "head-import-fails" else template.format(n=0),
        template.format(n=1),
    )
    assert result == {"outcome": "skipped", "examples": [], "reason": reason}


def test_o9_b15_a_unit_missing_on_base_is_import_failed(tmp_path: Path) -> None:
    result = _worker(tmp_path, "def g(x: int) -> int:\n    return x\n", IDENTITY)
    assert result == {"outcome": "skipped", "examples": [], "reason": "import_failed"}


def test_o9_b15_a_method_is_called_on_an_instance_built_on_each_side(tmp_path: Path) -> None:
    body = (
        "class Counter:\n"
        "    def __init__(self, start: int) -> None:\n"
        "        self.start = start\n\n"
        "    def bump(self, n: int) -> int:\n"
        "        return self.start {sign} n\n"
    )
    result = _worker(tmp_path, body.format(sign="+"), body.format(sign="-"), name="Counter.bump")
    examples = _check_examples(result)
    assert examples[0] == {"input": "self=Counter(start=0), n=1", "base": "1", "head": "-1"}


def test_o9_b15_one_seed_gives_one_result(tmp_path: Path) -> None:
    base = "def f(xs: list[int]) -> int:\n    return sum(xs)\n"
    head = "def f(xs: list[int]) -> int:\n    return sum(xs[1:])\n"
    first = _spawn(tmp_path / "1", base, head, seed="11")
    second = _spawn(tmp_path / "2", base, head, seed="11")
    assert first.stdout == second.stdout
    examples = _check_examples(json.loads(first.stdout))
    assert examples[0] == {"input": "xs=[1]", "base": "1", "head": "0"}


def test_o9_b15_max_reported_limits_the_examples(tmp_path: Path) -> None:
    examples = _check_examples(_worker(tmp_path, ABS, IDENTITY, max_reported="2"), most=2)
    assert len(examples) == 2
    assert examples[0]["input"] == "x=-1"


def test_o9_b15_addresses_are_masked_and_long_reprs_are_cut(tmp_path: Path) -> None:
    body = "def f(x: bool) -> object:\n    return object() if x else {letter!r} * 500\n"
    result = _worker(tmp_path, body.format(letter="a"), body.format(letter="b"))
    # `<object object at 0x...>` is the same text on both sides once the address is masked.
    (example,) = _check_examples(result)
    assert example["input"] == "x=False"
    assert example["base"] == "'" + "a" * (diff_worker.MAX_REPR - 2) + "\u2026"
    assert example["head"] == "'" + "b" * (diff_worker.MAX_REPR - 2) + "\u2026"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--base-root", "b", "--head-root", "h", "--module", "calc"],
        ["--base-root", "b", "--head-root", "h", "--module", "calc", "--name", "f", "--nope", "1"],
        ["--base-root", "b", "--head-root", "h", "--module", "calc", "--name", "f"]
        + ["--max-examples", "many"],
        ["--base-root", "b", "--head-root", "h", "--module", "calc", "--name", "f"]
        + ["--max-examples", "0"],
        ["--base-root", "b", "--head-root", "h", "--module", "calc", "--name", "f"]
        + ["--per-call-timeout", "0"],
        ["--base-root", "b", "--head-root", "h", "--module", "calc", "--name", "f"]
        + ["--max-reported", "0"],
    ],
    ids=["none", "no-name", "unknown-flag", "not-a-number", "no-examples", "no-time", "no-report"],
)
def test_o9_b15_bad_arguments_return_2_and_print_no_result(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert diff_worker.main(argv) == 2
    assert capsys.readouterr().out == ""


def test_o9_b15_bad_arguments_exit_2_as_a_command(tmp_path: Path) -> None:
    done = _spawn(tmp_path, ABS, IDENTITY, max_examples="many")
    assert done.returncode == 2
    assert done.stdout == ""
    assert done.stderr.strip() != ""
