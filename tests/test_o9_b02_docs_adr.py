"""Bead B02, prior art and the three ADRs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PRIOR_ART = "docs/prior-art.md"
ADR_1 = "docs/adr/0001-mutation-engine.md"
ADR_2 = "docs/adr/0002-sandbox.md"
ADR_3 = "docs/adr/0003-schema-versioning.md"
ADRS = (ADR_1, ADR_2, ADR_3)
DOCS = (PRIOR_ART, *ADRS)
SOURCES = tuple(Path("specs", "O9", name) for name in ("one-pager.md", "spec.md"))
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)[^)]*\)")
URL = re.compile(r"https?://[^\s)>\]\"'`|]+")
TOOLS = (
    ("Vouch", "https://github.com/mitchellh/vouch"),
    ("Good Egg", "https://github.com/2ndSetAI/good-egg"),
    ("maintainer-radar", "https://github.com/jackspiece/maintainer-radar"),
    ("CodeRabbit Verify", "https://www.coderabbit.ai/blog/introducing-coderabbit-verify"),
    ("agent-acceptance", "https://github.com/KlldYKG/agent-acceptance"),
    ("python-mutation-report", "https://github.com/marketplace/actions/python-mutation-report"),
    ("diff-cover", "https://github.com/Bachmann1234/diff_cover"),
    ("mutmut", "https://github.com/boxed/mutmut"),
    (
        "GitHub pull request limits",
        "https://github.blog/changelog/2026-06-17-limit-open-pull-requests-for-users-without-write-access/",
    ),
)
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


def _rows(text: str) -> list[list[str]]:
    """The cells of every Markdown table row in ``text``."""
    return [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in text.splitlines()
        if line.strip().startswith("|")
    ]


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


def test_o9_b02_prior_art_opens_with_title_and_source_date() -> None:
    text = _text(PRIOR_ART)
    assert text.startswith("# Prior art\n")
    intro = text.split("\n## ", 1)[0]
    assert "5 December 2026" in intro
    second_level = [line for line in text.splitlines() if line.startswith("## ")]
    assert second_level == ["## Tools", "## Positioning", "## To re-check"]


def test_o9_b02_prior_art_table_has_the_fixed_header() -> None:
    rows = _rows(_section(_text(PRIOR_ART), "## Tools"))
    assert rows[0] == ["Tool", "What it does", "What it means for patch-evidence"]
    assert all(set(cell) <= set("-: ") and cell for cell in rows[1]), "separator row expected"
    assert len(rows) >= 2 + len(TOOLS) + 1
    assert all(len(row) == 3 for row in rows), "every row has three cells"


@pytest.mark.parametrize(("tool", "url"), TOOLS, ids=[tool for tool, _ in TOOLS])
def test_o9_b02_prior_art_lists_tool_with_its_link(tool: str, url: str) -> None:
    rows = _rows(_section(_text(PRIOR_ART), "## Tools"))
    matching = [row for row in rows if f"[{tool}]({url})" in row[0]]
    assert len(matching) == 1, f"expected one row whose first cell is [{tool}]({url})"
    assert all(cell for cell in matching[0]), "no cell of the row may be empty"


def test_o9_b02_prior_art_marks_what_was_not_found_as_unverified() -> None:
    rows = _rows(_section(_text(PRIOR_ART), "## Tools"))
    toolkit = [row for row in rows if "OSS Maintainer Toolkit" in row[0]]
    assert len(toolkit) == 1
    assert "(unverified)" in " ".join(toolkit[0])
    assert "](" not in toolkit[0][0], "a project that was never found has no link"


def test_o9_b02_prior_art_urls_come_from_the_spec_sources() -> None:
    text = _text(PRIOR_ART)
    # In the oss-factory monorepo the specs sit in internal/patch-evidence/, outside the project; a published copy has none
    homes = (ROOT, ROOT.parent.parent / "internal" / ROOT.name)
    files = [h / rel for h in homes for rel in SOURCES if (h / rel).is_file()]
    if len(files) < len(SOURCES):
        pytest.skip("the O9 spec sources are not in this copy of the project")
    sources = "\n".join(f.read_text(encoding="utf-8") for f in files)
    seen = 0
    for line in text.splitlines():
        for match in URL.findall(line):
            url = match.rstrip(".,;:")
            seen += 1
            assert url.startswith("https://"), f"{url} is not https"
            assert url in sources or "(unverified)" in line, (
                f"{url} is in neither source file and its line is not marked (unverified)"
            )
    assert seen >= len(TOOLS)


def test_o9_b02_prior_art_positioning_paragraph() -> None:
    body = _section(_text(PRIOR_ART), "## Positioning")
    assert len(body.split()) >= 40, "the positioning paragraph is too thin"
    for word in ("deterministic", "coverage", "mutation", "differential", "pull_request_target"):
        assert word in body, f"{word!r} is missing from the positioning paragraph"
    assert "adr/0001-mutation-engine.md" in LINK.findall(body)


def test_o9_b02_prior_art_names_what_to_recheck() -> None:
    body = _section(_text(PRIOR_ART), "## To re-check")
    assert "agent-acceptance" in body
    assert "operator" in body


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


@pytest.mark.parametrize("rel", DOCS)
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


@pytest.mark.parametrize("rel", DOCS)
def test_o9_b02_documents_are_clean(rel: str) -> None:
    text = _text(rel)
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert not EMAIL.search(text), f"{rel} holds an email address"
    lowered = text.lower()
    assert "co-authored-by" not in lowered and "generated with" not in lowered
