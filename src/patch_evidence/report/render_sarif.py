"""SARIF 2.1.0 for code-scanning upload."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from patch_evidence.explain import measures_of
from patch_evidence.report.model import clip

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"

_REPORTED = ("pass", "warn", "fail")
_Result = tuple[str, int, str, dict[str, Any]]


def _list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list) else []  # pyright: ignore[reportUnknownArgumentType]


def _dicts(value: object) -> list[dict[str, Any]]:
    return [item for item in _list(value) if isinstance(item, dict)]  # pyright: ignore[reportUnknownVariableType]


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}  # pyright: ignore[reportUnknownVariableType]


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _uri(file: object) -> str | None:
    if not isinstance(file, str) or not file or file.startswith("/") or "\\" in file:
        return None
    if ".." in file.split("/"):
        return None
    return quote(file, safe="/")


def _location(file: object, start: object, end: object | None) -> dict[str, Any] | None:
    uri = _uri(file)
    first = _int(start)
    if uri is None or first is None:
        return None
    region: dict[str, int] = {"startLine": first}
    last = _int(end)
    if last is not None:
        region["endLine"] = last
    return {
        "physicalLocation": {
            "artifactLocation": {"uri": uri, "uriBaseId": "%SRCROOT%"},
            "region": region,
        }
    }


def _sort_key(item: tuple[str, dict[str, Any] | None]) -> tuple[str, int, str]:
    text, location = item
    if location is None:
        return ("", 0, text)
    physical = location["physicalLocation"]
    return (physical["artifactLocation"]["uri"], physical["region"]["startLine"], text)


def _check_items(
    check_id: str, evidence: Mapping[str, Any], unit_places: Mapping[str, tuple[Any, Any, Any]]
) -> list[tuple[str, dict[str, Any] | None]]:
    items: list[tuple[str, dict[str, Any] | None]] = []
    if check_id == "tests.delta":
        for test_id in _list(evidence.get("new_failures")):
            items.append((f"Test passes on base and fails on head: {test_id}.", None))
    elif check_id == "tests.fail_to_pass":
        for test in _dicts(evidence.get("tests")):
            if test.get("verdict") == "pre_pass":
                items.append((f"Test already passes on base: {test.get('id')}.", None))
    elif check_id == "coverage.changed_lines":
        for entry in _dicts(evidence.get("uncovered")):
            lines = _list(entry.get("lines"))
            start = lines[0] if len(lines) > 0 else None
            end = lines[1] if len(lines) > 1 else start
            text = f"Changed lines {start}-{end} are not run by any test."
            items.append((text, _location(entry.get("file"), start, end)))
    elif check_id == "mutation.changed_lines":
        for entry in _dicts(evidence.get("survivors")):
            text = f"A mutant survives the tests: {entry.get('operator')}."
            items.append((text, _location(entry.get("file"), entry.get("line"), None)))
    elif check_id == "differential.behaviour":
        for unit in _dicts(evidence.get("units")):
            if unit.get("outcome") != "diverged":
                continue
            name = unit.get("name")
            examples = _dicts(unit.get("examples"))
            if examples:
                first = examples[0]
                text = (
                    f"Behaviour change in {name}: input {first.get('input')} gave "
                    f"{first.get('base')} on base and {first.get('head')} on head."
                )
            else:
                text = f"Behaviour change in {name}."
            place = unit_places.get(str(name))
            location = _location(place[0], place[1], place[2]) if place else None
            items.append((text, location))
    return items


def render(report: Mapping[str, object]) -> dict[str, object]:
    checks = _dicts(report.get("checks"))
    version = _mapping(report.get("tool")).get("version")

    unit_places: dict[str, tuple[Any, Any, Any]] = {}
    for check in checks:
        if check.get("id") != "diff.units":
            continue
        for unit in _dicts(_mapping(check.get("evidence")).get("units")):
            lines = _list(unit.get("lines"))
            if len(lines) >= 2:
                unit_places.setdefault(
                    str(unit.get("name")), (unit.get("file"), lines[0], lines[1])
                )

    rules: list[dict[str, Any]] = []
    seen: set[str] = set()
    results: list[dict[str, Any]] = []
    for check in checks:
        check_id = str(check.get("id"))
        if check_id not in seen:
            seen.add(check_id)
            text = measures_of(check_id) or check_id
            rules.append({"id": check_id, "shortDescription": {"text": text}})
        status = check.get("status")
        if status not in _REPORTED:
            continue
        evidence = _mapping(check.get("evidence"))
        level = (
            "error"
            if status == "fail"
            else "note"
            if check_id == "differential.behaviour"
            else "warning"
        )
        for text, location in sorted(_check_items(check_id, evidence, unit_places), key=_sort_key):
            result: dict[str, Any] = {
                "ruleId": check_id,
                "level": level,
                "message": {"text": clip(text)},
            }
            if location is not None:
                result["locations"] = [location]
            results.append(result)

    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {"driver": {"name": "patch-evidence", "version": version, "rules": rules}},
                "results": results,
            }
        ],
    }
