"""The report digest: sha256 of canonical JSON, without the fields that vary between runs."""

from __future__ import annotations

import hashlib
import json
from typing import cast

_VOLATILE = ("duration_ms", "used_seconds", "report_digest")


def _stable(value: object) -> object:
    if isinstance(value, dict):
        items = cast(dict[str, object], value)
        return {k: _stable(v) for k, v in items.items() if k not in _VOLATILE}
    if isinstance(value, list):
        return [_stable(v) for v in cast(list[object], value)]
    return value


def canonical(report: dict[str, object]) -> bytes:
    """UTF-8 JSON with sorted keys and no whitespace, minus timings and the digest itself."""
    text = json.dumps(_stable(report), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def report_digest(report: dict[str, object]) -> str:
    return "sha256:" + hashlib.sha256(canonical(report)).hexdigest()
