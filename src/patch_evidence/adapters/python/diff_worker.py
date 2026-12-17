"""The in-sandbox side of the differential check: generate inputs, call base and head, compare.

Run as `python -m patch_evidence.adapters.python.diff_worker`.

This is the one module of the tool that imports and calls analysed code. It imports only the
standard library, and `hypothesis` once the arguments are accepted. The worker process imports the
head version to read its signature and to draw inputs; every call of a unit happens in a child
process, one per side, that has only its own root on `sys.path`.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import math
import os
import pickle
import re
import select
import struct
import subprocess
import sys
import time
import typing
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from random import Random

MAX_REPR = 200
MAX_INPUT = 500
_ELLIPSIS = "…"
_ADDRESS = re.compile(r"0x[0-9a-fA-F]+")
_HEADER = struct.Struct(">Q")
_MAX_MESSAGE = 1_000_000
_HANDSHAKE_S = 30.0
_WRITE_CHUNK = 4096

# Run with `python -c`: argv is root, other root, module, name, "1" when an instance is built.
# Standard library only, and independent of this module, so that the child imports nothing of the
# tool and sees only its own root.
_CHILD_SOURCE = r"""
import importlib, json, os, pickle, re, struct, sys

MAX_REPR = 200


def finish(text):
    text = re.sub(r"0x[0-9a-fA-F]+", "0x…", text)
    if len(text) > MAX_REPR:
        text = text[: MAX_REPR - 1] + "…"
    return text


def read_exact(stream, size):
    chunks = []
    while size > 0:
        chunk = stream.read(size)
        if not chunk:
            return None
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def send(stream, payload):
    stream.write(struct.pack(">Q", len(payload)) + payload)


def main():
    root, other, module, name, instance = sys.argv[1:6]
    sys.dont_write_bytecode = True
    inbound = os.fdopen(os.dup(0), "rb", buffering=0)
    outbound = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    drop = {os.path.realpath(other), os.path.realpath(os.getcwd())}
    kept = [p for p in sys.path if os.path.realpath(p or ".") not in drop]
    sys.path[:] = [root] + kept
    owner = None
    unit = None
    parts = name.split(".")
    try:
        loaded = importlib.import_module(module)
        if len(parts) == 1:
            unit = getattr(loaded, parts[0])
        elif len(parts) == 2:
            owner = getattr(loaded, parts[0])
            getattr(owner, parts[1])
        else:
            raise LookupError(name)
        ready = True
    except BaseException:  # noqa: BLE001
        ready = False
    send(outbound, json.dumps({"ok": ready}).encode())
    if not ready:
        return
    while True:
        header = read_exact(inbound, 8)
        if header is None:
            return
        data = read_exact(inbound, struct.unpack(">Q", header)[0])
        if data is None:
            return
        try:
            ctor_args, ctor_kwargs, args, kwargs = pickle.loads(data)
            if owner is None:
                func = unit
            elif instance == "1":
                func = getattr(owner(*ctor_args, **ctor_kwargs), parts[1])
            else:
                func = getattr(owner, parts[1])
            text = repr(func(*args, **kwargs))
        except BaseException as exc:  # noqa: BLE001
            try:
                kind = type(exc)
                text = "raises %s.%s" % (kind.__module__, kind.__qualname__)
            except BaseException:  # noqa: BLE001
                text = "raises"
        send(outbound, json.dumps({"r": finish(text)}).encode())


main()
"""


def _finish(text: str, limit: int = MAX_REPR) -> str:
    """Mask addresses, then cut to `limit` characters, the last one `…` when cut."""
    text = _ADDRESS.sub("0x" + _ELLIPSIS, text)
    if len(text) > limit:
        text = text[: limit - 1] + _ELLIPSIS
    return text


def _safe_repr(value: object) -> str:
    try:
        return _finish(repr(value))
    except BaseException:  # noqa: BLE001
        return "<repr failed>"


class _Unusable(Exception):
    """The unit cannot be driven; `args[0]` is the reason."""


# --------------------------------------------------------------------------------------------
# One child process per side.


def _write_all(fd: int, data: bytes, deadline: float) -> bool:
    view = memoryview(data)
    while len(view):
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        try:
            _, writable, _ = select.select([], [fd], [], left)
            if not writable:
                return False
            written = os.write(fd, view[:_WRITE_CHUNK])
        except (OSError, ValueError):
            return False
        view = view[written:]
    return True


def _read_exact(fd: int, size: int, deadline: float) -> bytes | None:
    chunks: list[bytes] = []
    while size > 0:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        try:
            readable, _, _ = select.select([fd], [], [], left)
            if not readable:
                return None
            chunk = os.read(fd, min(size, 65536))
        except (OSError, ValueError):
            return None
        if not chunk:
            return None
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def _read_message(fd: int, deadline: float) -> dict[str, object] | None:
    header = _read_exact(fd, _HEADER.size, deadline)
    if header is None:
        return None
    (size,) = _HEADER.unpack(header)
    if size > _MAX_MESSAGE:
        return None
    body = _read_exact(fd, size, deadline)
    if body is None:
        return None
    try:
        message = json.loads(body)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None
    return typing.cast("dict[str, object]", message)


@dataclass
class _Side:
    root: Path
    other: Path
    module: str
    name: str
    instance: bool
    timeout_s: float
    proc: subprocess.Popen[bytes] | None = field(default=None, repr=False)

    def start(self) -> bool:
        """Start the child and wait until it has imported the module and found the unit."""
        self.stop()
        argv = [
            sys.executable,
            "-c",
            _CHILD_SOURCE,
            str(self.root),
            str(self.other),
            self.module,
            self.name,
            "1" if self.instance else "0",
        ]
        try:
            self.proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
            )
        except OSError:
            self.proc = None
            return False
        assert self.proc.stdout is not None
        deadline = time.monotonic() + max(_HANDSHAKE_S, self.timeout_s)
        message = _read_message(self.proc.stdout.fileno(), deadline)
        if message is None or message.get("ok") is not True:
            self.stop()
            return False
        return True

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.kill()
        except OSError:
            pass
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        proc.wait()

    def call(self, payload: bytes) -> str:
        """The text of one call: a repr, `raises <type>`, `timeout` or `crashed`."""
        if (self.proc is None or self.proc.poll() is not None) and not self.start():
            return "crashed"
        proc = self.proc
        assert proc is not None and proc.stdin is not None and proc.stdout is not None
        deadline = time.monotonic() + self.timeout_s
        framed = _HEADER.pack(len(payload)) + payload
        sent = _write_all(proc.stdin.fileno(), framed, deadline)
        message = _read_message(proc.stdout.fileno(), deadline) if sent else None
        text = message.get("r") if message is not None else None
        if isinstance(text, str):
            return _finish(text)
        timed_out = time.monotonic() >= deadline
        self.stop()
        return "timeout" if timed_out else "crashed"


# --------------------------------------------------------------------------------------------
# The unit under test, as the head version defines it.


@dataclass
class _Param:
    name: str
    kind: object
    hint: object
    constructor: bool


@dataclass
class _Unit:
    params: list[_Param]
    class_name: str | None
    instance: bool


def _positional_only(param: _Param) -> bool:
    return param.kind == inspect.Parameter.POSITIONAL_ONLY


def _signature_params(
    func: Callable[..., object], skip_first: bool, constructor: bool
) -> list[_Param]:
    try:
        parameters = list(inspect.signature(func).parameters.values())
        hints = typing.get_type_hints(func)
    except Exception as exc:
        raise _Unusable("no_strategy") from exc
    if skip_first:
        parameters = parameters[1:]
    params: list[_Param] = []
    for parameter in parameters:
        if parameter.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            raise _Unusable("no_strategy")
        if parameter.name not in hints:
            raise _Unusable("no_strategy")
        params.append(_Param(parameter.name, parameter.kind, hints[parameter.name], constructor))
    return params


def _describe(module: object, name: str) -> _Unit:
    parts = name.split(".")
    try:
        if len(parts) == 1:
            func = getattr(module, parts[0])
            if not inspect.isfunction(func) or inspect.iscoroutinefunction(func):
                raise _Unusable("no_strategy")
            return _Unit(_signature_params(func, False, False), None, False)
        if len(parts) != 2:
            raise _Unusable("import_failed")
        owner = getattr(module, parts[0])
        raw = inspect.getattr_static(owner, parts[1])
    except _Unusable:
        raise
    except Exception as exc:
        raise _Unusable("import_failed") from exc
    if not inspect.isclass(owner):
        raise _Unusable("no_strategy")
    method: Callable[..., object]
    if isinstance(raw, staticmethod):
        method = typing.cast("Callable[..., object]", raw.__func__)  # pyright: ignore[reportUnknownMemberType]
        skip = False
    elif isinstance(raw, classmethod):
        method = typing.cast("Callable[..., object]", raw.__func__)  # pyright: ignore[reportUnknownMemberType]
        skip = True
    elif inspect.isfunction(raw):
        method = raw
        skip = True
    else:
        raise _Unusable("no_strategy")
    if inspect.iscoroutinefunction(method):
        raise _Unusable("no_strategy")
    params: list[_Param] = []
    instance = not isinstance(raw, staticmethod)
    if instance and owner.__init__ is not object.__init__:
        params += _signature_params(owner.__init__, True, True)
    params += _signature_params(method, skip, False)
    return _Unit(params, parts[0], instance)


def _input_text(unit: _Unit, values: Sequence[object]) -> str:
    own = [
        f"{p.name}={_safe_repr(v)}"
        for p, v in zip(unit.params, values, strict=True)
        if p.constructor
    ]
    rest = [
        f"{p.name}={_safe_repr(v)}"
        for p, v in zip(unit.params, values, strict=True)
        if not p.constructor
    ]
    parts = rest
    if unit.instance:
        parts = [f"self={unit.class_name}({', '.join(own)})", *rest]
    return _finish(", ".join(parts), MAX_INPUT)


def _call_payload(unit: _Unit, values: Sequence[object]) -> bytes:
    ctor_args: list[object] = []
    ctor_kwargs: dict[str, object] = {}
    args: list[object] = []
    kwargs: dict[str, object] = {}
    for param, value in zip(unit.params, values, strict=True):
        if param.constructor:
            if _positional_only(param):
                ctor_args.append(value)
            else:
                ctor_kwargs[param.name] = value
        elif _positional_only(param):
            args.append(value)
        else:
            kwargs[param.name] = value
    return pickle.dumps((ctor_args, ctor_kwargs, args, kwargs))


# --------------------------------------------------------------------------------------------


def _result(
    outcome: str, examples: list[dict[str, str]], reason: str | None = None
) -> dict[str, object]:
    result: dict[str, object] = {"outcome": outcome, "examples": examples}
    if reason is not None:
        result["reason"] = reason
    return result


def _skipped(reason: str) -> dict[str, object]:
    return _result("skipped", [], reason)


def compare(
    base_root: Path,
    head_root: Path,
    module: str,
    name: str,
    *,
    max_examples: int,
    per_call_timeout_s: float,
    seed: int,
    max_reported: int = 3,
) -> dict[str, object]:
    from hypothesis import HealthCheck, Phase, find, settings
    from hypothesis import strategies as st
    from hypothesis.errors import NoSuchExample

    sys.dont_write_bytecode = True
    base_root = base_root.resolve()
    head_root = head_root.resolve()
    sides: list[_Side] = []
    try:
        # 1. Import the head version here, and both versions in their own child.
        sys.path.insert(0, str(head_root))
        try:
            loaded = importlib.import_module(module)
            unit = _describe(loaded, name)
        except _Unusable as unusable:
            if unusable.args[0] == "import_failed":
                return _skipped("import_failed")
            unit = None
            reason = str(unusable.args[0])
        except BaseException:  # noqa: BLE001
            return _skipped("import_failed")
        else:
            reason = ""
        instance = unit.instance if unit is not None else False
        base = _Side(base_root, head_root, module, name, instance, per_call_timeout_s)
        head = _Side(head_root, base_root, module, name, instance, per_call_timeout_s)
        sides = [base, head]
        if not (base.start() and head.start()):
            return _skipped("import_failed")
        if unit is None:
            return _skipped(reason)

        # 2. Build the strategies.
        try:
            strategy = st.tuples(*(st.from_type(p.hint) for p in unit.params))  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001
            return _skipped("no_strategy")

        # 3. Search.
        cache: dict[str, tuple[str, str]] = {}
        excluded: set[str] = set()
        skip: list[str] = []

        def diverges(values: Sequence[object]) -> bool:
            if skip:
                return False
            text = _input_text(unit, values)
            if text in excluded:
                return False
            pair = cache.get(text)
            if pair is None:
                try:
                    payload = _call_payload(unit, values)
                except Exception:  # noqa: BLE001
                    skip.append("unpicklable")
                    return False
                pair = (base.call(payload), head.call(payload))
                cache[text] = pair
            return pair[0] != pair[1]

        examples: list[dict[str, str]] = []
        options = settings(
            max_examples=max_examples,
            database=None,
            deadline=None,
            derandomize=False,
            suppress_health_check=list(HealthCheck),  # pyright: ignore[reportArgumentType]
            phases=[Phase.generate, Phase.shrink],
            print_blob=False,
        )
        while len(examples) < max_reported:
            try:
                found = find(strategy, diverges, settings=options, random=Random(seed))
            except NoSuchExample:
                break
            except Exception:  # noqa: BLE001
                if skip:
                    break
                return _skipped("no_strategy")
            if skip:
                break
            text = _input_text(unit, found)
            pair = cache[text]
            examples.append({"input": text, "base": pair[0], "head": pair[1]})
            excluded.add(text)
        if skip:
            return _skipped(skip[0])
        return _result("diverged" if examples else "same", examples)
    finally:
        for side in sides:
            side.stop()
        try:
            sys.path.remove(str(head_root))
        except ValueError:
            pass


class _ArgumentError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> typing.NoReturn:
        raise _ArgumentError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="diff_worker", add_help=False, allow_abbrev=False)
    parser.add_argument("--base-root", required=True, type=Path)
    parser.add_argument("--head-root", required=True, type=Path)
    parser.add_argument("--module", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--max-examples", type=int, default=200)
    parser.add_argument("--per-call-timeout", type=float, default=2.0)
    parser.add_argument("--seed", type=int, default=1337)
    parser.add_argument("--max-reported", type=int, default=3)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
        if options.max_examples <= 0 or options.max_reported <= 0:
            raise _ArgumentError("--max-examples and --max-reported must be above 0")
        if not math.isfinite(options.per_call_timeout) or options.per_call_timeout <= 0:
            raise _ArgumentError("--per-call-timeout must be a positive number")
    except _ArgumentError as problem:
        sys.stderr.write(f"diff_worker: error: {problem}\n")
        return 2
    # Whatever analysed code prints, here or in a child, goes to standard error.
    sys.stdout.flush()
    answer = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    result = compare(
        options.base_root,
        options.head_root,
        options.module,
        options.name,
        max_examples=options.max_examples,
        per_call_timeout_s=options.per_call_timeout,
        seed=options.seed,
        max_reported=options.max_reported,
    )
    answer.write(json.dumps(result) + "\n")
    answer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
