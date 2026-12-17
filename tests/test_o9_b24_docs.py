"""Bead B24, README quick start, user docs and changelog."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from patch_evidence import config
from patch_evidence.report.model import CHECK_IDS

ROOT = Path(__file__).resolve().parents[1]
README = "README.md"
QUICKSTART = "docs/quickstart.md"
CONFIG = "docs/config.md"
PRIVACY = "docs/privacy.md"
EVALS = "docs/evals.md"
NEW_DOCS = (QUICKSTART, CONFIG, PRIVACY, EVALS)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)[^)]*\)")
FENCE = re.compile(r"^```([a-z]*)\n(.*?)^```$", flags=re.DOTALL | re.MULTILINE)
RUN_FLAGS = {
    "--path",
    "--base",
    "--head",
    "--config",
    "--stages",
    "--seed",
    "--out",
    "--repo",
    "--pr",
    "--author",
    "--llm",
    "--sandbox",
    "--sandbox-image",
    "--fail-on",
    "--test-command",
    "--timeout",
}
STATUSES = ("pass", "warn", "fail", "skipped", "error")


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


def _rows(text: str) -> list[list[str]]:
    """The cells of every Markdown table row; a `|` inside a cell is written `\\|`."""
    return [
        [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        for line in text.splitlines()
        if line.strip().startswith("|")
    ]


def _row(rows: list[list[str]], first_cell: str) -> list[str]:
    matching = [row for row in rows if row[0] == first_cell]
    assert len(matching) == 1, f"expected exactly one table row starting with {first_cell}"
    return matching[0]


def _quick_start_commands() -> list[str]:
    blocks = FENCE.findall(_section(_text(README), "## Quick start"))
    assert blocks, "no fenced block under ## Quick start"
    return [
        line.strip()
        for line in blocks[0][1].splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _config_example() -> str:
    blocks = [body for language, body in FENCE.findall(_text(CONFIG)) if language == "yaml"]
    assert len(blocks) == 1, "docs/config.md holds exactly one yaml block"
    return blocks[0]


def test_o9_b24_readme_quick_start_is_five_commands_or_fewer() -> None:
    commands = _quick_start_commands()
    assert 1 <= len(commands) <= 5, commands
    assert re.match(r"(uv run )?patch-evidence run\b", commands[-1]), commands[-1]
    assert not any(command.endswith("\\") for command in commands), "one command per line"
    assert not any("pip install patch-evidence" in command for command in commands)


def test_o9_b24_readme_quick_start_uses_only_flags_the_cli_has() -> None:
    used = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", _quick_start_commands()[-1]))
    assert used <= RUN_FLAGS, f"unknown flags in the quick start: {sorted(used - RUN_FLAGS)}"


def test_o9_b24_readme_states_the_exit_codes() -> None:
    section = _section(_text(README), "## Exit codes")
    for code in ("`0`", "`1`", "`2`"):
        assert code in section, f"exit code {code} is not explained"
    assert "fail_on" in section


def test_o9_b24_readme_links_to_the_docs() -> None:
    targets = set(LINK.findall(_section(_text(README), "## Documentation")))
    for target in (*NEW_DOCS, "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md", "LICENSE"):
        assert target in targets, f"README does not link to {target}"
    for optional in ("docs/security.md", "docs/prior-art.md"):
        if (ROOT / optional).is_file():
            assert optional in targets, f"README does not link to {optional}"


def test_o9_b24_readme_describes_the_whole_tool() -> None:
    text = _text(README)
    assert text.startswith("# patch-evidence\n")
    assert "first slice" not in text.lower(), "the README still describes the first slice"
    for check_id in CHECK_IDS[:6]:
        assert f"`{check_id}`" in text, f"README does not name {check_id}"
    assert "evidence.json" in text and "evidence.md" in text
    assert "Apache-2.0" in text
    assert "pip install patch-evidence" not in text
    assert not EMAIL.search(text)
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_o9_b24_quickstart_covers_local_run_report_and_pull_requests() -> None:
    text = _text(QUICKSTART)
    assert text.startswith("# Quick start\n")
    second_level = [line for line in text.splitlines() if line.startswith("## ")]
    assert second_level == ["## Run it locally", "## Read the report", "## Run it on pull requests"]

    local = _section(text, "## Run it locally")
    for command in ("patch-evidence run", "patch-evidence render", "patch-evidence explain"):
        assert command in local, f"{command!r} is not shown"
    assert "--sandbox" in local

    report = _section(text, "## Read the report")
    for check_id in CHECK_IDS:
        assert f"`{check_id}`" in report, f"{check_id} is not explained"
    for status in STATUSES:
        assert f"`{status}`" in report, f"status {status} is not explained"
    assert "fail_on" in report

    pulls = _section(text, "## Run it on pull requests")
    targets = LINK.findall(pulls)
    assert "../examples/workflows/patch-evidence-analyze.yml" in targets
    assert "../examples/workflows/patch-evidence-comment.yml" in targets
    assert "publish: description" in pulls
    assert "<!-- patch-evidence:start -->" in pulls and "<!-- patch-evidence:end -->" in pulls


def test_o9_b24_config_doc_has_a_row_for_every_key_with_its_default() -> None:
    rows = _rows(_text(CONFIG))
    assert rows[0] == ["Key", "Type", "Default", "Meaning"]
    defaults = config.Config()
    assert f"{defaults.version}" in _row(rows, "`version`")[2]
    assert defaults.language in _row(rows, "`language`")[2]
    assert '["."]' in _row(rows, "`src`")[2]
    assert config.DEFAULT_TEST_COMMAND in _row(rows, "`test_command`")[2]
    assert _row(rows, "`install_command`")[2]
    for key, value in (
        ("budget.total_minutes", defaults.budget.total_minutes),
        ("budget.mutation.max_mutants", defaults.budget.max_mutants),
        ("budget.differential.max_examples", defaults.budget.max_examples),
        ("budget.differential.per_call_timeout_s", defaults.budget.per_call_timeout_s),
    ):
        number = rf"(?<![\d.]){value:g}(?:\.0+)?(?![\d.])"
        assert re.search(number, _row(rows, f"`{key}`")[2]), f"{key}: default {value:g}"
    stages = _row(rows, "`stages`")[2]
    for stage in config.DEFAULT_STAGES:
        assert stage in stages
    assert "properties" not in stages
    assert _row(rows, "`llm`")[3]
    for key in config.FAIL_ON_KEYS:
        row = _row(rows, f"`fail_on.{key}`")
        assert all(row), f"fail_on.{key}: every cell is filled"


def test_o9_b24_config_doc_example_is_a_valid_config() -> None:
    example = _config_example()
    loaded = cast(dict[str, Any], yaml.safe_load(example))
    assert set(loaded) == {
        "version",
        "language",
        "src",
        "test_command",
        "install_command",
        "budget",
        "stages",
        "fail_on",
    }
    assert set(loaded["budget"]) == {"total_minutes", "mutation", "differential"}
    assert set(loaded["budget"]["mutation"]) == {"max_mutants"}
    assert set(loaded["budget"]["differential"]) == {"max_examples", "per_call_timeout_s"}
    assert set(loaded["fail_on"]) == set(config.FAIL_ON_KEYS)

    parsed = config.parse(example)
    assert parsed.version == 1
    assert parsed.test_command == loaded["test_command"]
    assert parsed.budget.max_mutants == loaded["budget"]["mutation"]["max_mutants"]
    assert set(parsed.stages) == set(loaded["stages"]) <= set(config.STAGES)


def test_o9_b24_config_doc_says_where_the_config_comes_from() -> None:
    text = _text(CONFIG)
    assert text.startswith("# Configuration\n")
    assert config.CONFIG_NAME in text
    assert "read from the base revision" in text
    assert "--config" in text
    for stage in config.STAGES:
        assert f"`{stage}`" in text, f"stage {stage} is not named"
    assert "exit code 2" in text


def test_o9_b24_privacy_doc_says_what_leaves_the_machine() -> None:
    text = _text(PRIVACY)
    assert text.startswith("# Privacy\n")
    for term in ("telemetry", "LLM", "install_command", "GitHub API", "evidence.json"):
        assert term in text, f"{term!r} is not addressed"


def test_o9_b24_evals_doc_gives_commands_and_targets() -> None:
    text = _text(EVALS)
    assert text.startswith("# Evals\n")
    second_level = [line for line in text.splitlines() if line.startswith("## ")]
    assert second_level == ["## Seeded bugs", "## Historical replay", "## Results"]
    seeded = _section(text, "## Seeded bugs")
    assert "python -m evals.seeded_bugs.harness" in seeded
    assert "60%" in seeded
    replay = _section(text, "## Historical replay")
    assert "python -m evals.historical_replay.harness --list" in replay
    assert "5%" in replay and "100%" in replay
    assert "operator" in replay and "prs.example.json" in replay


def test_o9_b24_evals_doc_results_table_holds_measured_results_only() -> None:
    rows = _rows(_section(_text(EVALS), "## Results"))
    assert rows[0] == ["Eval", "Target", "Result", "Run on"]
    seeded = _row(rows, "Seeded bugs")
    assert "60%" in seeded[1]
    result = re.fullmatch(r"(\d{1,3}\.\d)% \((\d{1,2})/10\)", seeded[2])
    assert result, f"seeded-bug result {seeded[2]!r} is not `<score>% (<flagged>/10)`"
    assert float(result.group(1)) == round(100 * int(result.group(2)) / 10, 1)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", seeded[3])
    replay = _row(rows, "Historical replay")
    assert "5%" in replay[1] and "100%" in replay[1]
    assert replay[2] == "not run" or re.fullmatch(r"\d{1,3}\.\d% fail, .+", replay[2])
    assert replay[3] == "-" or re.fullmatch(r"\d{4}-\d{2}-\d{2}", replay[3])


def test_o9_b24_changelog_has_the_first_version() -> None:
    text = _text("CHANGELOG.md")
    second_level = [line for line in text.splitlines() if line.startswith("## ")]
    assert second_level[0] == "## [Unreleased]"
    assert re.fullmatch(r"## \[0\.1\.0\]( - \d{4}-\d{2}-\d{2})?", second_level[1]), second_level
    entry = _section(text, second_level[1])
    assert "### Added" in entry.splitlines()
    bullets = [line for line in entry.splitlines() if line.startswith("- ")]
    assert len(bullets) >= 5
    for term in ("patch-evidence run", "evidence.json", "digest"):
        assert term in entry, f"the 0.1.0 entry does not mention {term!r}"


@pytest.mark.parametrize("rel", (README, *NEW_DOCS))
def test_o9_b24_links_are_https_or_resolve_in_the_repository(rel: str) -> None:
    targets = LINK.findall(_text(rel))
    relative: list[str] = []
    for target in targets:
        if target.startswith(("https://", "#")):
            continue
        assert "://" not in target and not target.startswith("mailto:"), f"{rel}: {target}"
        assert (ROOT / rel).parent.joinpath(target.split("#")[0]).exists(), f"{rel}: {target}"
        relative.append(target)
    assert relative, f"{rel} links to no other file of the repository"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_o9_b24_new_docs_are_clean(rel: str) -> None:
    text = _text(rel)
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert not EMAIL.search(text), f"{rel} holds an email address"
    lowered = text.lower()
    assert "co-authored-by" not in lowered and "generated with" not in lowered
    assert "pip install patch-evidence" not in lowered
