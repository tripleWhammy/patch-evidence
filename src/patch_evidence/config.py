"""`.patch-evidence.yml`, version 1: loader, defaults and validation."""

from __future__ import annotations

import math
import posixpath
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

CONFIG_NAME = ".patch-evidence.yml"
MAX_CONFIG_BYTES = 65_536
STAGES: tuple[str, ...] = ("diff", "tests", "coverage", "mutation", "differential", "properties")
DEFAULT_STAGES: tuple[str, ...] = ("diff", "tests", "coverage", "mutation", "differential")
FAIL_ON_KEYS: tuple[str, ...] = (
    "new_test_failures",
    "pre_pass_tests",
    "changed_line_coverage_below",
    "mutation_score_below",
)
DEFAULT_TEST_COMMAND = "python -m pytest"


class ConfigError(Exception):
    """The config cannot be used. The message names the key path, for example ``fail_on.x``."""


@dataclass(frozen=True)
class FailOn:
    new_test_failures: bool = False
    pre_pass_tests: bool = False
    changed_line_coverage_below: float | None = None
    mutation_score_below: float | None = None


@dataclass(frozen=True)
class Budget:
    total_minutes: float = 10.0
    max_mutants: int = 50
    max_examples: int = 200
    per_call_timeout_s: float = 2.0


@dataclass(frozen=True)
class Config:
    version: int = 1
    language: str = "python"
    src: tuple[str, ...] = (".",)
    test_command: str = DEFAULT_TEST_COMMAND
    install_command: str | None = None
    test_timeout_s: float = 600.0  # per run of the test command; set by `--timeout`, not by YAML
    budget: Budget = field(default_factory=Budget)
    stages: tuple[str, ...] = DEFAULT_STAGES
    fail_on: FailOn = field(default_factory=FailOn)


_MAX_MESSAGE = 300
_TOP_KEYS = frozenset(
    {
        "version",
        "language",
        "src",
        "test_command",
        "install_command",
        "budget",
        "stages",
        "llm",
        "fail_on",
    }
)
_BUDGET_KEYS = frozenset({"total_minutes", "mutation", "differential"})
_MUTATION_KEYS = frozenset({"max_mutants"})
_DIFFERENTIAL_KEYS = frozenset({"max_examples", "per_call_timeout_s"})
_BOOL_RULES = ("new_test_failures", "pre_pass_tests")
_THRESHOLDS = ("changed_line_coverage_below", "mutation_score_below")


def _err(message: str) -> ConfigError:
    """A one-line error of at most 300 characters."""
    flat = "".join(ch if ch.isprintable() else " " for ch in message)
    return ConfigError(" ".join(flat.split())[:_MAX_MESSAGE])


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _mapping(value: object, path: str) -> dict[object, object]:
    if not isinstance(value, dict):
        raise _err(f"{path}: must be a mapping")
    return {k: v for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]


def _check_keys(mapping: dict[object, object], allowed: frozenset[str], prefix: str) -> None:
    for key in mapping:
        if not isinstance(key, str) or key not in allowed:
            name = key if isinstance(key, str) else repr(key)
            raise _err(f"unknown key: {prefix}{name}")


def _present(mapping: dict[object, object], key: str) -> object | None:
    return mapping.get(key)


def _number_in(
    value: object, path: str, low: float, high: float, *, low_open: bool = False
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _err(f"{path}: must be a number")
    try:
        number = float(value)
    except OverflowError:
        raise _err(f"{path}: out of range") from None
    if not math.isfinite(number):
        raise _err(f"{path}: out of range")
    below = number <= low if low_open else number < low
    if below or number > high:
        raise _err(f"{path}: out of range")
    return number


def _int_in(value: object, path: str, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise _err(f"{path}: must be an integer")
    number: int = value
    if number < low or number > high:
        raise _err(f"{path}: out of range")
    return number


def _command(value: object, path: str) -> str:
    if not isinstance(value, str):
        raise _err(f"{path}: must be a string")
    if not value.strip():
        raise _err(f"{path}: must not be blank")
    return value


def _stages(value: object, path: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise _err(f"{path}: must be a list")
    seen: set[str] = set()
    for item in value:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(item, str):
            raise _err(f"{path}: item must be a string")
        if item not in STAGES:
            raise _err(f"{path}: unknown stage {item}")
        if item in seen:
            raise _err(f"{path}: duplicate stage {item}")
        seen.add(item)
    return tuple(stage for stage in STAGES if stage in seen)


def _src(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _err("src: must be a list")
    items: list[object] = list(value)  # pyright: ignore[reportUnknownArgumentType]
    if not items:
        raise _err("src: must not be empty")
    out: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item:
            raise _err("src: item must be a non-empty string")
        if item.startswith("/") or "\\" in item or ".." in item.split("/"):
            raise _err(f"src: bad path {item}")
        norm = posixpath.normpath(item)
        if norm not in out:
            out.append(norm)
    return tuple(out)


def _budget(raw: object) -> Budget:
    mapping = _mapping(raw, "budget")
    _check_keys(mapping, _BUDGET_KEYS, "budget.")
    values: dict[str, float | int] = {}
    total = _present(mapping, "total_minutes")
    if total is not None:
        values["total_minutes"] = _number_in(total, "budget.total_minutes", 0, 600, low_open=True)
    mutation = _present(mapping, "mutation")
    if mutation is not None:
        sub = _mapping(mutation, "budget.mutation")
        _check_keys(sub, _MUTATION_KEYS, "budget.mutation.")
        count = _present(sub, "max_mutants")
        if count is not None:
            values["max_mutants"] = _int_in(count, "budget.mutation.max_mutants", 0, 1000)
    differential = _present(mapping, "differential")
    if differential is not None:
        sub = _mapping(differential, "budget.differential")
        _check_keys(sub, _DIFFERENTIAL_KEYS, "budget.differential.")
        examples = _present(sub, "max_examples")
        if examples is not None:
            values["max_examples"] = _int_in(
                examples, "budget.differential.max_examples", 1, 10_000
            )
        timeout = _present(sub, "per_call_timeout_s")
        if timeout is not None:
            values["per_call_timeout_s"] = _number_in(
                timeout, "budget.differential.per_call_timeout_s", 0, 60, low_open=True
            )
    return replace(Budget(), **values)  # type: ignore[arg-type]


def _fail_on(raw: object) -> FailOn:
    mapping = _mapping(raw, "fail_on")
    _check_keys(mapping, frozenset(FAIL_ON_KEYS), "fail_on.")
    values: dict[str, bool | float] = {}
    for key in _BOOL_RULES:
        value = _present(mapping, key)
        if value is not None:
            if not isinstance(value, bool):
                raise _err(f"fail_on.{key}: must be a boolean")
            values[key] = value
    for key in _THRESHOLDS:
        value = _present(mapping, key)
        if value is not None:
            values[key] = _number_in(value, f"fail_on.{key}", 0, 100)
    return replace(FailOn(), **values)  # type: ignore[arg-type]


def parse(text: str) -> Config:
    if len(text.encode("utf-8", errors="surrogatepass")) > MAX_CONFIG_BYTES:
        raise _err("config is too large")
    try:
        documents = list(yaml.load_all(text, Loader=yaml.SafeLoader))
    except (yaml.YAMLError, RecursionError, ValueError, OverflowError, TypeError) as exc:
        detail = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise _err(f"invalid YAML: {detail}") from None
    if len(documents) > 1:
        raise _err("invalid YAML: more than one document")
    raw: object = documents[0] if documents else None
    if raw is None:
        return Config()
    top = _mapping(raw, "config")
    _check_keys(top, _TOP_KEYS, "")

    values: dict[str, object] = {}
    version = _present(top, "version")
    if version is not None:
        if not _is_int(version) or version != 1:
            raise _err("version: must be the integer 1")
        values["version"] = 1
    language = _present(top, "language")
    if language is not None:
        if language != "python":
            raise _err('language: must be "python"')
        values["language"] = "python"
    src = _present(top, "src")
    if src is not None:
        values["src"] = _src(src)
    for key in ("test_command", "install_command"):
        command = _present(top, key)
        if command is not None:
            values[key] = _command(command, key)
    budget = _present(top, "budget")
    if budget is not None:
        values["budget"] = _budget(budget)
    stages = _present(top, "stages")
    if stages is not None:
        values["stages"] = _stages(stages, "stages")
    fail_on = _present(top, "fail_on")
    if fail_on is not None:
        values["fail_on"] = _fail_on(fail_on)
    return replace(Config(), **values)  # type: ignore[arg-type]


def load(path: Path | None) -> Config:
    if path is None:
        return Config()
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise _err(f"cannot read config {path}: {exc.strerror or type(exc).__name__}") from None
    if len(data) > MAX_CONFIG_BYTES:
        raise _err(f"config {path} is too large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _err(f"config {path} is not UTF-8") from None
    return parse(text)


def with_overrides(
    config: Config,
    *,
    fail_on: Collection[str] = (),
    stages: Sequence[str] | None = None,
    test_command: str | None = None,
    test_timeout_s: float | None = None,
) -> Config:
    result = config
    if fail_on:
        rules: dict[str, bool] = {}
        for key in fail_on:
            if key not in _BOOL_RULES:
                raise _err(f"fail_on.{key}: not an overridable rule")
            rules[key] = True
        result = replace(result, fail_on=replace(result.fail_on, **rules))
    if stages is not None:
        if isinstance(stages, str):
            raise _err("stages: must be a list")
        result = replace(result, stages=_stages(list(stages), "stages"))
    if test_command is not None:
        result = replace(result, test_command=_command(test_command, "test_command"))
    if test_timeout_s is not None:
        result = replace(
            result,
            test_timeout_s=_number_in(test_timeout_s, "test_timeout_s", 0, math.inf, low_open=True),
        )
    return result
