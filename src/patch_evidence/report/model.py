"""The `evidence.json` report as plain JSON-shaped dicts, and the functions that build one."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from patch_evidence.report import schema
from patch_evidence.report.digest import report_digest

Status = Literal["pass", "warn", "fail", "skipped", "error"]

SCHEMA_ID = "https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1"
STATUS_ORDER: tuple[Status, ...] = ("fail", "error", "warn", "pass", "skipped")
CHECK_IDS: tuple[str, ...] = (
    "diff.units",
    "tests.delta",
    "tests.fail_to_pass",
    "coverage.changed_lines",
    "mutation.changed_lines",
    "differential.behaviour",
    "properties.proposed",
)
MAX_REPORT_BYTES = 1_000_000
MAX_TEXT = 500
MAX_HEADLINE = 300
ADAPTER_VERSIONS: Mapping[str, str] = {"python": "0.1"}


@dataclass(frozen=True)
class CheckResult:
    """What one check found. ``duration_ms`` is filled in by the pipeline."""

    id: str
    status: Status
    evidence: dict[str, object] = field(default_factory=dict[str, object])
    duration_ms: int = 0


def clip(text: str, limit: int = MAX_TEXT) -> str:
    """`text` cut to `limit` characters, the last one an ellipsis when something was cut."""
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"


def check_record(result: CheckResult) -> dict[str, object]:
    return {
        "id": result.id,
        "status": result.status,
        "duration_ms": result.duration_ms,
        "evidence": dict(result.evidence),
    }


def worst_status(statuses: Iterable[str]) -> Status:
    seen = set(statuses)
    for status in seen:
        if status not in STATUS_ORDER:
            raise ValueError(f"unknown status: {status!r}")
    for status in STATUS_ORDER:
        if status in seen:
            return status
    return "skipped"


def _count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0


def _size(items: object) -> int:
    return len(cast(list[object], items)) if isinstance(items, list) else 0


def _part(check_id: str, evidence: Mapping[str, object]) -> str | None:
    if check_id == "tests.delta":
        failures = _size(evidence.get("new_failures"))
        return f"new test failures: {failures}" if failures else None
    if check_id == "tests.fail_to_pass":
        if not _size(evidence.get("tests")):
            return None
        valid = _count(evidence.get("valid"))
        total = (
            valid
            + _count(evidence.get("pre_pass"))
            + _count(evidence.get("broken"))
            + _count(evidence.get("error"))
        )
        return f"{valid}/{total} new tests fail on base and pass on head"
    if check_id == "coverage.changed_lines":
        percent = evidence.get("percent")
        if isinstance(percent, (int, float)) and not isinstance(percent, bool):
            return f"tests cover {percent:g}% of changed lines"
        return None
    if check_id == "mutation.changed_lines":
        total = _count(evidence.get("total"))
        if total > 0:
            return f"{_count(evidence.get('survived'))}/{total} mutants survived"
        return None
    if check_id == "differential.behaviour":
        if _count(evidence.get("compared")) > 0:
            return f"behaviour changes: {_count(evidence.get('diverged'))}"
        return None
    return None


def headline(checks: Sequence[Mapping[str, object]]) -> str:
    first: dict[str, Mapping[str, object]] = {}
    for check in checks:
        check_id = check.get("id")
        if isinstance(check_id, str) and check_id not in first:
            first[check_id] = check
    parts: list[str] = []
    for check_id in CHECK_IDS:
        found = first.get(check_id)
        if found is None or found.get("status") not in ("pass", "warn", "fail"):
            continue
        evidence = found.get("evidence")
        if not isinstance(evidence, Mapping):
            continue
        part = _part(check_id, cast(Mapping[str, object], evidence))
        if part is not None:
            parts.append(part)
    if not parts:
        return "Nothing to check"
    text = "; ".join(parts)
    return clip(text[0].upper() + text[1:], MAX_HEADLINE)


def build_report(
    *,
    repo: str,
    pr: int | None,
    base_sha: str,
    head_sha: str,
    seed: int,
    sandbox: str,
    total_minutes: float,
    used_seconds: int,
    checks: Sequence[CheckResult],
    vouch: Mapping[str, object],
    tool_version: str,
) -> dict[str, object]:
    records = [check_record(result) for result in checks]
    report: dict[str, object] = {
        "schema": SCHEMA_ID,
        "repo": repo,
        "pr": pr,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "tool": {
            "name": "patch-evidence",
            "version": tool_version,
            "adapters": dict(ADAPTER_VERSIONS),
        },
        "seed": seed,
        "sandbox": sandbox,
        "budget": {"total_minutes": total_minutes, "used_seconds": used_seconds},
        "summary": {
            "status": worst_status(str(record["status"]) for record in records),
            "headline": headline(records),
        },
        "checks": records,
        "vouch": dict(vouch),
    }
    report["report_digest"] = report_digest(report)
    truncate(report)
    schema.validate(report)
    return report


def _lists(report: Mapping[str, object]) -> list[tuple[int, int, str, dict[str, object]]]:
    """Every cuttable list: (negated length, check index, key, its evidence dict)."""
    found: list[tuple[int, int, str, dict[str, object]]] = []
    checks = report.get("checks")
    if not isinstance(checks, list):
        return found
    for index, check in enumerate(cast(list[object], checks)):
        if not isinstance(check, dict):
            continue
        evidence = cast(dict[str, object], check).get("evidence")
        if not isinstance(evidence, dict):
            continue
        evidence = cast(dict[str, object], evidence)
        for key, value in evidence.items():
            if key != "fail_on" and isinstance(value, list) and value:
                found.append((-len(cast(list[object], value)), index, key, evidence))
    return found


def truncate(report: dict[str, object], max_bytes: int = MAX_REPORT_BYTES) -> dict[str, object]:
    def size(candidate: Mapping[str, object]) -> int:
        return len(dumps(candidate).encode("utf-8"))

    if size(report) <= max_bytes:
        return report
    had_digest = "report_digest" in report
    original_digest = report.pop("report_digest", None)
    cut = False
    try:
        while True:
            probe = dict(report)
            if had_digest:
                probe["report_digest"] = report_digest(report)
            if size(probe) <= max_bytes:
                break
            candidates = _lists(report)
            if not candidates:
                raise ValueError(f"report cannot be cut below {max_bytes} bytes")
            _, _, key, evidence = min(candidates, key=lambda c: (c[0], c[1], c[2]))
            items = cast(list[object], evidence[key])
            evidence[key] = items[: len(items) // 2]
            evidence["truncated"] = True
            report["truncated"] = True
            cut = True
    finally:
        if had_digest:
            report["report_digest"] = report_digest(report) if cut else original_digest
    return report


def dumps(report: Mapping[str, object]) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
