"""Bead B02, the three ADRs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADR_1 = "docs/adr/0001-mutation-engine.md"
ADR_2 = "docs/adr/0002-sandbox.md"
ADR_3 = "docs/adr/0003-schema-versioning.md"
ADRS = (ADR_1, ADR_2, ADR_3)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)[^)]*\)")
ADR_HEADINGS = ["## Status", "## Context", "## Decision", "## Consequences"]
ADR_TERMS = {
    ADR_1: (
        "libcst",
        "mutmut",
        "3.10.0",
        "https://github.com/boxed/mutmut",
        "arithmetic",
        "comparison",
        "boolean",
        "constant",
        "return",
        "deletion",
        "cmp:<→<=",
        "max_mutants",
        "seed",
        "timeout",
        "survived",
        "score",
    ),
    ADR_2: (
        "container",
        "Docker",
        "Podman",
        "network",
        "install",
        "environment",
        '"sandbox": "none"',
        "https://securitylab.github.com/resources/github-actions-preventing-pwn-requests/",
    ),
    ADR_3: (
        "`https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1`",
        "sha256:",
        "UTF-8",
        "sorted",
        "whitespace",
        "report_digest",
        "duration_ms",
        "used_seconds",
        "additive",
        "unknown keys",
        "v2",
        "../../schema/evidence-v1.json",
    ),
}


def _text(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), f"{rel} does not exist"
    return path.read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    """The text under ``heading`` up to the next heading of the same or a higher level."""
    lines = text.splitlines()
    assert heading in lines, f"heading {heading!r} is missing"
    level = len(heading) - len(heading.lstrip("#"))
    body: list[str] = []
    fenced = False
    for line in lines[lines.index(heading) + 1 :]:
        if line.lstrip().startswith("```"):
            fenced = not fenced
        marks = len(line) - len(line.lstrip("#"))
        if not fenced and 0 < marks <= level and line[marks : marks + 1] == " ":
            break
        body.append(line)
    return "\n".join(body).strip()


@pytest.mark.parametrize(("rel", "number"), list(zip(ADRS, (1, 2, 3), strict=True)), ids=ADRS)
def test_o9_b02_adr_has_the_four_sections_in_order(rel: str, number: int) -> None:
    text = _text(rel)
    first = text.splitlines()[0]
    assert re.fullmatch(rf"# ADR 000{number}: \S.*", first), first
    second_level = [line for line in text.splitlines() if line.startswith("## ")]
    assert second_level == ADR_HEADINGS
    for heading in ADR_HEADINGS:
        assert _section(text, heading), f"{rel}: nothing under {heading}"
    assert _section(text, "## Status").splitlines()[0].startswith("Accepted")


@pytest.mark.parametrize("rel", ADRS)
def test_o9_b02_adr_records_its_decision(rel: str) -> None:
    lowered = _text(rel).lower()
    for term in ADR_TERMS[rel]:
        assert term.lower() in lowered, f"{rel} does not mention {term!r}"


def test_o9_b02_adr_decision_sections_state_the_choice() -> None:
    assert "libcst" in _section(_text(ADR_1), "## Decision")
    sandbox = _section(_text(ADR_2), "## Decision")
    assert "container" in sandbox and "network" in sandbox
    schema = _section(_text(ADR_3), "## Decision")
    assert "https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1" in schema


@pytest.mark.parametrize("rel", ADRS)
def test_o9_b02_links_are_https_or_resolve_in_the_repository(rel: str) -> None:
    text = _text(rel)
    targets = LINK.findall(text)
    assert targets, f"{rel} has no link at all"
    for target in targets:
        if target.startswith(("https://", "#")):
            continue
        assert "://" not in target and not target.startswith("mailto:"), f"{rel}: {target}"
        assert (ROOT / rel).parent.joinpath(target.split("#")[0]).exists(), f"{rel}: {target}"
    assert "patch-evidence.dev" not in " ".join(targets), "the schema id is code, not a link"


@pytest.mark.parametrize("rel", ADRS)
def test_o9_b02_documents_are_clean(rel: str) -> None:
    text = _text(rel)
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert not EMAIL.search(text), f"{rel} holds an email address"
    lowered = text.lower()
    assert "co-authored-by" not in lowered and "generated with" not in lowered
