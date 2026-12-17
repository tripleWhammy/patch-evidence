"""Validation of a report against `schema/evidence-v1.json`."""

from __future__ import annotations

import json
import pkgutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

_MAX_LINES = 100
_MAX_TEXT = 500
_NAME = "evidence-v1.json"


class SchemaError(Exception):
    """The report does not match the schema. ``errors`` holds one line per problem."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def load_schema() -> dict[str, object]:
    try:
        data = pkgutil.get_data("patch_evidence", f"_schema/{_NAME}")
    except OSError:
        data = None
    if data is not None:
        text = data.decode("utf-8")
    else:
        text = (Path(__file__).resolve().parents[3] / "schema" / _NAME).read_text("utf-8")
    return cast(dict[str, object], json.loads(text))


def _whole_string(node: object) -> None:
    """Make every `pattern` match the whole string: `$` also matches before a final newline."""
    if isinstance(node, dict):
        mapping = cast(dict[str, object], node)
        pattern = mapping.get("pattern")
        if isinstance(pattern, str) and pattern.endswith("$") and not pattern.endswith("\\$"):
            mapping["pattern"] = pattern[:-1] + "\\Z"
        for value in mapping.values():
            _whole_string(value)
    elif isinstance(node, list):
        for item in cast(list[object], node):
            _whole_string(item)


def _line(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= _MAX_TEXT else flat[: _MAX_TEXT - 1] + "\u2026"


def _path(parts: list[object]) -> str:
    out = "$"
    for part in parts:
        out += f"[{part}]" if isinstance(part, int) else f".{part}"
    return out


def errors(report: object) -> list[str]:
    if not isinstance(report, dict):
        return [_line(f"$: the report must be a JSON object, not {type(report).__name__}")]
    try:
        schema = load_schema()
        _whole_string(schema)
        validator: Any = Draft202012Validator(schema)
        found = cast(list[ValidationError], list(validator.iter_errors(report)))
        lines = {
            _line(f"{_path(list(cast(list[object], e.absolute_path)))}: {e.message}") for e in found
        }
    except Exception as exc:  # noqa: BLE001  # the checker never raises: say what went wrong instead
        return [_line(f"$: the report could not be checked: {type(exc).__name__}")]
    return sorted(lines)[:_MAX_LINES]


def validate(report: Mapping[str, object]) -> None:
    found = errors(report)
    if found:
        raise SchemaError(found)
