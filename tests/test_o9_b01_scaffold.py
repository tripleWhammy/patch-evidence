"""Bead B01, scaffold files and CI."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CI = ".github/workflows/ci.yml"
TEXT_FILES = ("CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)[^)]*\)")
PINNED = re.compile(r"^[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}$")
LICENCE_SECTIONS = (
    "1. Definitions.",
    "2. Grant of Copyright License.",
    "3. Grant of Patent License.",
    "4. Redistribution.",
    "5. Submission of Contributions.",
    "6. Trademarks.",
    "7. Disclaimer of Warranty.",
    "8. Limitation of Liability.",
    "9. Accepting Warranty or Additional Liability.",
)


def _text(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), f"{rel} does not exist"
    return path.read_text(encoding="utf-8")


def _workflow() -> dict[Any, Any]:
    loaded = yaml.safe_load(_text(CI))
    assert isinstance(loaded, dict), "ci.yml is not a YAML mapping"
    return cast(dict[Any, Any], loaded)


def _triggers(workflow: dict[Any, Any]) -> Any:
    """The `on:` block. PyYAML reads the bare key `on` as the boolean True (YAML 1.1)."""
    return workflow["on"] if "on" in workflow else workflow.get(True)


def _jobs(workflow: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict) and jobs, "ci.yml has no jobs"
    return cast(dict[str, dict[str, Any]], jobs)


def _steps(workflow: dict[Any, Any]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for job in _jobs(workflow).values():
        steps.extend(cast(list[dict[str, Any]], job.get("steps") or []))
    return steps


def _scripts(workflow: dict[Any, Any]) -> str:
    return "\n".join(str(step["run"]) for step in _steps(workflow) if "run" in step)


def test_o9_b01_licence_is_the_apache_2_text() -> None:
    text = _text("LICENSE")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    assert lines[0] == "Apache License"
    assert lines[1] == "Version 2.0, January 2004"
    assert "http://www.apache.org/licenses/" in lines[2]
    assert "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION" in text
    position = -1
    for section in LICENCE_SECTIONS:
        found = text.find(section)
        assert found > position, f"section {section!r} is missing or out of order"
        position = found
    assert text.find("END OF TERMS AND CONDITIONS") > position


def test_o9_b01_licence_has_nothing_added() -> None:
    text = _text("LICENSE")
    assert text.endswith("\n") and not text.endswith("\n\n")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Copyright "):
            assert stripped == "Copyright [yyyy] [name of copyright owner]", stripped
    assert not EMAIL.search(text)
    notices = [path.name for path in ROOT.iterdir() if path.name.upper().startswith("NOTICE")]
    assert notices == []


def test_o9_b01_contributing_gives_setup_and_every_check() -> None:
    text = _text("CONTRIBUTING.md")
    assert text.startswith("# Contributing\n")
    for command in (
        "uv sync --frozen",
        "uv run pytest -q tests",
        "uv run ruff check .",
        "uv run ruff format --check .",
        "uv run pyright",
        "uv run mypy",
    ):
        assert command in text, f"{command!r} is not in CONTRIBUTING.md"


def test_o9_b01_contributing_states_the_workflow_rules() -> None:
    text = _text("CONTRIBUTING.md")
    assert "pull_request_target" in text
    assert re.search(r"\bsha\b", text, flags=re.IGNORECASE), "the pinning rule is missing"
    assert "SECURITY.md" in LINK.findall(text)
    lowered = text.lower()
    for wording in ("sign-off", "signed-off", "certificate of origin", "license agreement"):
        assert wording not in lowered, f"CONTRIBUTING.md must not mention {wording!r}"


def test_o9_b01_security_policy_reports_privately() -> None:
    text = _text("SECURITY.md")
    assert text.startswith("# Security policy\n")
    headings = [line for line in text.splitlines() if line.startswith("## ")]
    assert headings[:2] == ["## Supported versions", "## Reporting a vulnerability"]
    lowered = text.lower()
    assert "private vulnerability reporting" in lowered
    assert "public issue" in lowered
    assert "token" in lowered or "secret" in lowered
    assert not re.search(r"within \d+", lowered), "no response time may be promised"


def test_o9_b01_changelog_starts_with_unreleased() -> None:
    text = _text("CHANGELOG.md")
    assert text.startswith("# Changelog\n")
    assert "https://keepachangelog.com/en/1.1.0/" in LINK.findall(text)
    second_level = [line for line in text.splitlines() if line.startswith("## ")]
    assert second_level and second_level[0] == "## [Unreleased]"


@pytest.mark.parametrize("rel", TEXT_FILES)
def test_o9_b01_text_files_are_clean(rel: str) -> None:
    text = _text(rel)
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert not EMAIL.search(text), f"{rel} holds an email address"
    lowered = text.lower()
    assert "co-authored-by" not in lowered and "generated with" not in lowered
    for target in LINK.findall(text):
        if target.startswith(("https://", "#")):
            continue
        assert "://" not in target and not target.startswith("mailto:"), target
        assert (ROOT / rel).parent.joinpath(target.split("#")[0]).exists(), f"{rel}: {target}"


def test_o9_b01_ci_triggers_are_pull_request_and_push_to_main() -> None:
    triggers = _triggers(_workflow())
    assert isinstance(triggers, dict), "`on` must be a mapping"
    on = cast(dict[str, Any], triggers)
    assert set(on) == {"pull_request", "push"}
    assert isinstance(on["push"], dict)
    assert cast(dict[str, Any], on["push"]).get("branches") == ["main"]


def test_o9_b01_ci_token_is_read_only() -> None:
    workflow = _workflow()
    assert workflow.get("permissions") == {"contents": "read"}
    for name, job in _jobs(workflow).items():
        assert "permissions" not in job, f"job {name} sets its own permissions"


def test_o9_b01_ci_actions_are_pinned_to_commit_shas() -> None:
    workflow = _workflow()
    used = [str(step["uses"]) for step in _steps(workflow) if "uses" in step]
    assert used, "ci.yml uses no action, not even a checkout"
    for reference in used:
        assert PINNED.match(reference), f"{reference} is not pinned to a 40-hex commit sha"
    checkouts = [
        step
        for step in _steps(workflow)
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts, "ci.yml has no checkout step"
    for step in checkouts:
        assert cast(dict[str, Any], step.get("with") or {}).get("persist-credentials") is False


def test_o9_b01_ci_runs_every_gate_in_order() -> None:
    scripts = _scripts(_workflow())
    position = -1
    for command in (
        "uv sync --frozen",
        "uv run ruff check .",
        "uv run ruff format --check .",
        "uv run pyright",
        "uv run mypy",
        "uv run pytest -q tests",
    ):
        found = scripts.find(command)
        assert found > position, f"{command!r} is missing from the run steps or out of order"
        position = found
    assert "3.11" in _text(CI), "the tests must run on Python 3.11"


def test_o9_b01_ci_jobs_are_bounded_and_cannot_be_ignored() -> None:
    workflow = _workflow()
    for name, job in _jobs(workflow).items():
        assert str(job.get("runs-on", "")).startswith("ubuntu-"), f"job {name}: runs-on"
        minutes = job.get("timeout-minutes")
        assert isinstance(minutes, int) and 0 < minutes <= 30, f"job {name}: timeout-minutes"
        assert "continue-on-error" not in job
    for step in _steps(workflow):
        assert "continue-on-error" not in step


def test_o9_b01_ci_has_no_secret_privileged_trigger_or_inline_expression() -> None:
    raw = _text(CI)
    assert "pull_request_target" not in raw
    assert "secrets." not in raw
    assert "github.token" not in raw
    scripts = _scripts(_workflow())
    assert "${{" not in scripts, "a run script must not interpolate an expression"
    assert not re.search(r"curl[^\n]*\|\s*(ba)?sh\b", scripts), "no script piped into a shell"
