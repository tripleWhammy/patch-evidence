"""`evidence.md`: one short comment, summary line first, 40 lines or fewer."""

from __future__ import annotations

import re
from typing import cast

MARKER = "<!-- patch-evidence -->"
MAX_LINES = 40
_LABEL = {
    "valid": "fails on base, passes on head",
    "pre_pass": "already passes on base",
    "broken": "fails on head",
    "error": "could not run on base",
}


def escape(text: str) -> str:
    """Repository-derived text made safe for a Markdown table cell."""
    out = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for char in ("\\", "`", "|", "*", "_", "[", "]", "(", ")", "#", "!", "~"):
        out = out.replace(char, "\\" + char)
    return " ".join(out.split())


_URL = re.compile(r"https://[A-Za-z0-9._~:/?#&=%+@-]+")
_SHOWN = ("pass", "warn", "fail")
_HEADERS: dict[str, tuple[str, ...]] = {
    "tests.delta": ("Test", "Kind"),
    "tests.fail_to_pass": ("Test", "Result"),
    "coverage.changed_lines": ("File", "Lines"),
    "mutation.changed_lines": ("File", "Line", "Operator"),
    "differential.behaviour": ("Unit", "Input", "Base", "Head"),
}


def _dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    items = cast(list[object], value)
    return [cast(dict[str, object], v) for v in items if isinstance(v, dict)]


def _strs(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v) for v in cast(list[object], value)]


def _num(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _esc(value: object) -> str:
    return escape(str(value if value is not None else ""))


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _numbers_and_rows(check_id: str, ev: dict[str, object]) -> tuple[str | None, list[list[str]]]:
    rows: list[list[str]]
    if check_id == "tests.delta":
        if "new_failures" not in ev:
            return None, []
        fails, flaky = _strs(ev.get("new_failures")), _strs(ev.get("flaky"))
        rows = [[escape(t), "new failure"] for t in fails] + [[escape(t), "flaky"] for t in flaky]
        return f"{len(fails)} newly failing, {len(flaky)} flaky", rows
    if check_id == "tests.fail_to_pass":
        valid = _num(ev.get("valid"))
        n = valid + _num(ev.get("pre_pass")) + _num(ev.get("broken")) + _num(ev.get("error"))
        if n <= 0:
            return None, []
        rows = []
        for t in _dicts(ev.get("tests")):
            verdict = str(t.get("verdict", ""))
            rows.append([_esc(t.get("id")), _LABEL.get(verdict) or escape(verdict)])
        return f"{valid} of {n} new or changed tests fail on base and pass on head", rows
    if check_id == "coverage.changed_lines":
        changed = _num(ev.get("changed"))
        if changed <= 0:
            return None, []
        rows = []
        for u in _dicts(ev.get("uncovered")):
            span = [_num(x) for x in cast(list[object], u.get("lines") or [])]
            start, end = (span + [0, 0])[:2]
            rows.append([_esc(u.get("file")), f"{start}-{end}"])
        return f"{_num(ev.get('covered'))} of {changed} changed lines covered", rows
    if check_id == "mutation.changed_lines":
        total = _num(ev.get("total"))
        if total <= 0:
            return None, []
        rows = [
            [_esc(m.get("file")), str(_num(m.get("line"))), _esc(m.get("operator"))]
            for m in _dicts(ev.get("survivors"))
        ]
        return f"{_num(ev.get('survived'))} of {total} mutants survived", rows
    if check_id == "differential.behaviour":
        compared = _num(ev.get("compared"))
        if compared <= 0:
            return None, []
        rows = []
        for u in _dicts(ev.get("units")):
            if u.get("outcome") != "diverged":
                continue
            for ex in _dicts(u.get("examples"))[:3]:
                rows.append(
                    [
                        _esc(u.get("name")),
                        _esc(ex.get("input")),
                        _esc(ex.get("base")),
                        _esc(ex.get("head")),
                    ]
                )
        return (
            f"{_num(ev.get('diverged'))} of {compared} compared units show a behaviour change",
            rows,
        )
    return None, []


class _Block:
    def __init__(self, item: dict[str, object]) -> None:
        self.id = str(item.get("id", ""))
        self.status = str(item.get("status", ""))
        ev = item.get("evidence")
        evidence = cast(dict[str, object], ev) if isinstance(ev, dict) else {}
        self.numbers: str | None = None
        self.rows: list[list[str]] = []
        if self.status in _SHOWN:
            self.numbers, self.rows = _numbers_and_rows(self.id, evidence)
        reason = evidence.get("reason")
        self.reason = escape(str(reason)) if reason else ""
        self.shown = 0

    def lines(self) -> list[str]:
        k = min(self.shown, len(self.rows))
        if k <= 0 or self.numbers is None:
            note = self.numbers if self.numbers is not None else self.reason
            tail = f": {note}" if note else ""
            return [f"- `{self.id}` {self.status}{tail}"]
        cols = len(_HEADERS[self.id])
        out = [
            f"<details><summary><code>{self.id}</code> {self.status}: {self.numbers}</summary>",
            "",
            _row(list(_HEADERS[self.id])),
            "|" + "---|" * cols,
        ]
        out += [_row(r) for r in self.rows[:k]]
        if k < len(self.rows):
            out.append(
                _row([f"and {len(self.rows) - k} more", "see evidence.json"] + [""] * (cols - 2))
            )
        return out + ["", "</details>"]

    @property
    def is_details(self) -> bool:
        return self.shown > 0 and self.numbers is not None and bool(self.rows)


def _layout(head: list[str], blocks: list[_Block], footer: str) -> list[str]:
    lines = list(head)
    previous_details = False
    for block in blocks:
        if previous_details and not block.is_details:
            lines.append("")
        lines += block.lines()
        previous_details = block.is_details
    return lines + ["", footer]


def render(report: dict[str, object], json_url: str | None = None) -> str:
    summary = cast(dict[str, object], report.get("summary") or {})
    head = [
        MARKER,
        f"**Patch Evidence: {summary.get('status', '')}.** {_esc(summary.get('headline'))}",
    ]
    vouch = report.get("vouch")
    if isinstance(vouch, dict):
        v = cast(dict[str, object], vouch)
        if v.get("present") is True:
            status = _esc(v.get("status")) if v.get("status") else "unknown"
            if v.get("author"):
                head.append(f"Vouch: @{_esc(v.get('author'))} is {status}.")
            else:
                head.append(f"Vouch: author is {status}.")
    footer = (
        f"Base `{str(report.get('base_sha', ''))[:10]}`, head `{str(report.get('head_sha', ''))[:10]}`. "
        f"Digest `{report.get('report_digest', '')}`."
    )
    if json_url is not None and _URL.fullmatch(json_url):
        footer += f" [Full JSON]({json_url})"
    blocks = [_Block(item) for item in _dicts(report.get("checks"))]
    changed = True
    while changed:
        changed = False
        for block in blocks:
            if block.numbers is None or block.shown >= len(block.rows):
                continue
            block.shown += 1
            if len(_layout(head, blocks, footer)) <= MAX_LINES:
                changed = True
            else:
                block.shown -= 1
    return "\n".join(_layout(head, blocks, footer)) + "\n"
