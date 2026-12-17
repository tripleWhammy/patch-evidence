"""Bead B20, the security model and repository-wide workflow checks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DOC = "docs/security.md"
CI = ".github/workflows/ci.yml"
ANALYSE = "examples/workflows/patch-evidence-analyze.yml"
COMMENT = "examples/workflows/patch-evidence-comment.yml"
ANALYSE_ACTION = "action/analyze/action.yml"
COMMENT_ACTION = "action/comment/action.yml"
REQUIRED = (CI, ANALYSE, COMMENT, ANALYSE_ACTION, COMMENT_ACTION)
YAML_ROOTS = ("action", "examples/workflows", ".github/workflows")
PINNED = re.compile(r"^[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}$")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)[^)]*\)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
HEADINGS = [
    "## Assets",
    "## Trust boundaries",
    "## Threats and mitigations",
    "## What is not covered",
]
TRIGGERS = {CI: {"pull_request", "push"}, ANALYSE: {"pull_request"}, COMMENT: {"workflow_run"}}
EVENT_FIELDS = {
    "github.event.workflow_run.id",
    "github.event.workflow_run.head_sha",
    "github.event.workflow_run.html_url",
    "github.event.workflow_run.event",
    "github.event.workflow_run.conclusion",
}


def _text(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), f"{rel} does not exist"
    return path.read_text(encoding="utf-8")


def _yaml(rel: str) -> dict[Any, Any]:
    loaded = yaml.safe_load(_text(rel))
    assert isinstance(loaded, dict), f"{rel} is not a YAML mapping"
    return cast(dict[Any, Any], loaded)


def _yaml_files() -> list[str]:
    """Every workflow and action file of the repository; the five known ones must exist."""
    for rel in REQUIRED:
        assert (ROOT / rel).is_file(), f"{rel} does not exist"
    found: set[str] = set(REQUIRED)
    for root in YAML_ROOTS:
        for pattern in ("*.yml", "*.yaml"):
            found.update(path.relative_to(ROOT).as_posix() for path in (ROOT / root).rglob(pattern))
    return sorted(found)


def _workflow_files() -> list[str]:
    return [rel for rel in _yaml_files() if "/workflows/" in rel]


def _triggers(workflow: dict[Any, Any]) -> set[str]:
    """The trigger names. PyYAML reads the bare key `on` as the boolean True (YAML 1.1)."""
    on: Any = workflow["on"] if "on" in workflow else workflow.get(True)
    if isinstance(on, str):
        return {on}
    if isinstance(on, (list, dict)):
        return {str(name) for name in cast(Any, on)}
    return set()


def _jobs(document: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    return cast(dict[str, dict[str, Any]], document.get("jobs") or {})


def _steps(document: dict[Any, Any]) -> list[dict[str, Any]]:
    """The steps of a workflow's jobs, or of a composite action."""
    steps: list[dict[str, Any]] = []
    for job in _jobs(document).values():
        steps.extend(cast(list[dict[str, Any]], job.get("steps") or []))
    runs = document.get("runs")
    if isinstance(runs, dict):
        steps.extend(cast(list[dict[str, Any]], cast(dict[str, Any], runs).get("steps") or []))
    return steps


def _uses(document: dict[Any, Any]) -> list[str]:
    at_job_level = [str(job["uses"]) for job in _jobs(document).values() if "uses" in job]
    return at_job_level + [str(step["uses"]) for step in _steps(document) if "uses" in step]


def _scripts(document: dict[Any, Any]) -> str:
    return "\n".join(str(step["run"]) for step in _steps(document) if "run" in step)


def _granted(workflow: dict[Any, Any]) -> dict[str, str]:
    """Every permission a workflow grants, top level and jobs together (the highest wins)."""
    blocks: list[Any] = [workflow.get("permissions")]
    blocks += [job["permissions"] for job in _jobs(workflow).values() if "permissions" in job]
    granted: dict[str, str] = {}
    for block in blocks:
        assert isinstance(block, dict), "permissions must be a mapping at every level"
        for scope, level in cast(dict[str, Any], block).items():
            assert level in ("read", "write", "none"), f"{scope}: {level}"
            if granted.get(scope) != "write":
                granted[scope] = str(level)
    return granted


def _checks_out(document: dict[Any, Any]) -> bool:
    return any("checkout" in reference.lower() for reference in _uses(document)) or bool(
        re.search(r"(^|[\s;&|(])git\s", _scripts(document), flags=re.MULTILINE)
    )


def _section(text: str, heading: str) -> str:
    assert heading in text, f"{heading} is missing"
    rest = text.split(heading, 1)[1]
    return rest.split("\n## ", 1)[0]


def test_o9_b20_every_action_in_every_yaml_file_is_pinned_to_a_commit_sha() -> None:
    total = 0
    for rel in _yaml_files():
        for reference in _uses(_yaml(rel)):
            total += 1
            assert PINNED.match(reference), f"{rel}: {reference} is not pinned to a commit sha"
    assert total >= 6, "checkouts, upload, download and the two own actions are expected"


def test_o9_b20_no_yaml_file_names_the_privileged_trigger_or_a_secret() -> None:
    for rel in _yaml_files():
        raw = _text(rel)
        assert "pull_request_target" not in raw, f"{rel} contains pull_request_target"
        assert "secrets." not in raw, f"{rel} reads a secret"
        assert not re.search(r"\bsecrets\s*[\[:]", raw), f"{rel} reads the secrets context"


def test_o9_b20_no_run_script_interpolates_an_expression() -> None:
    seen = 0
    for rel in _yaml_files():
        for step in _steps(_yaml(rel)):
            if "run" in step:
                seen += 1
                assert "${{" not in str(step["run"]), f"{rel}: expression inside a run script"
    assert seen >= 4, "the two actions and the CI workflow all run scripts"


def test_o9_b20_workflows_use_only_the_three_safe_triggers() -> None:
    for rel in _workflow_files():
        triggers = _triggers(_yaml(rel))
        assert triggers, f"{rel} has no trigger"
        if rel in TRIGGERS:
            assert triggers == TRIGGERS[rel], f"{rel}: {sorted(triggers)}"
        else:
            assert triggers <= {"pull_request", "push", "workflow_run"}, f"{rel}: {triggers}"


def test_o9_b20_only_the_comment_workflow_holds_a_write_permission() -> None:
    writers: dict[str, set[str]] = {}
    for rel in _workflow_files():
        granted = _granted(_yaml(rel))
        writes = {scope for scope, level in granted.items() if level == "write"}
        if writes:
            writers[rel] = writes
    assert writers == {COMMENT: {"checks", "pull-requests"}}


def test_o9_b20_a_write_token_and_a_checkout_never_meet() -> None:
    kinds: set[str] = set()
    for rel in _workflow_files():
        workflow = _yaml(rel)
        writes = "write" in _granted(workflow).values()
        checks_out = _checks_out(workflow)
        assert not (writes and checks_out), f"{rel} checks out code with a write token"
        kinds.add("writes" if writes else "checks out" if checks_out else "neither")
    # The comment action is the code that runs with the write token: it has no checkout either.
    assert not _checks_out(_yaml(COMMENT_ACTION))
    assert "checkout" not in _text(COMMENT_ACTION).lower()
    assert {"writes", "checks out"} <= kinds, "both kinds of workflow must have been examined"


def test_o9_b20_a_fork_pull_request_gets_no_secret_and_a_read_only_token() -> None:
    workflow = _yaml(ANALYSE)
    granted = _granted(workflow)
    assert granted, "the analyse workflow must set permissions"
    assert all(level in ("read", "none") for level in granted.values()), granted
    checkouts = [
        step
        for step in _steps(workflow)
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts, "the analyse workflow has no checkout step"
    for step in checkouts:
        assert cast(dict[str, Any], step.get("with") or {}).get("persist-credentials") is False
    for rel in (ANALYSE, ANALYSE_ACTION):
        assert "github.token" not in _text(rel), f"{rel} hands a token to a step"
        document = _yaml(rel)
        blocks = [document, *_jobs(document).values(), *_steps(document)]
        for block in blocks:
            for name in cast(dict[str, Any], block.get("env") or {}):
                assert not re.search(r"TOKEN|SECRET|PASSWORD", name.upper()), f"{rel}: env {name}"
        for step in _steps(document):
            given = cast(dict[str, Any], step.get("with") or {})
            assert not {"token", "github-token"} & set(given), f"{rel}: a step is given a token"


def test_o9_b20_the_trusted_workflow_reads_only_fields_github_sets() -> None:
    for rel in (COMMENT, COMMENT_ACTION):
        fields = set(re.findall(r"github\.event\.[A-Za-z0-9_.]*[A-Za-z0-9_]", _text(rel)))
        assert fields <= EVENT_FIELDS, f"{rel} reads {sorted(fields - EVENT_FIELDS)}"
    used = set(re.findall(r"github\.event\.[A-Za-z0-9_.]*[A-Za-z0-9_]", _text(COMMENT)))
    assert "github.event.workflow_run.head_sha" in used
    assert "github.event.workflow_run.id" in used


def test_o9_b20_the_two_example_workflows_fit_together() -> None:
    analyse, comment = _yaml(ANALYSE), _yaml(COMMENT)
    on: Any = comment["on"] if "on" in comment else comment.get(True)
    assert isinstance(on, dict)
    trigger = cast(dict[str, Any], cast(dict[str, Any], on).get("workflow_run") or {})
    assert isinstance(analyse.get("name"), str)
    assert trigger.get("workflows") == [analyse.get("name")]

    def artefact_name(document: dict[Any, Any], action: str) -> object:
        names = [
            cast(dict[str, Any], step.get("with") or {}).get("name")
            for step in _steps(document)
            if str(step.get("uses", "")).startswith(action)
        ]
        assert len(names) == 1, f"expected one {action} step"
        return names[0]

    uploaded = artefact_name(analyse, "actions/upload-artifact@")
    assert uploaded == artefact_name(comment, "actions/download-artifact@") == "patch-evidence"


def test_o9_b20_security_doc_has_the_four_sections_in_order() -> None:
    text = _text(DOC)
    assert text.startswith("# Security model\n")
    assert [line for line in text.splitlines() if line.startswith("## ")] == HEADINGS
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert len(text.splitlines()) <= 200
    for heading in HEADINGS:
        assert len(_section(text, heading).split()) >= 20, f"{heading} says almost nothing"


@pytest.mark.parametrize(
    ("threat", "words"),
    [
        ("fork pull requests", ("fork", "read-only")),
        ("pwn requests", ("pwn request", "pull_request_target")),
        ("artefact poisoning", ("artefact", "1,000,000", "schema", "digest", "re-render")),
        ("Markdown and HTML injection", ("markdown", "html", "escap")),
        ("pull request number spoofing", ("pr_number", "head sha")),
        ("config tampering", (".patch-evidence.yml", "base revision")),
        ("self-vouching", ("vouched.td",)),
        ("network exfiltration", ("network", "after install")),
        ("token leakage", ("github_token", "scrub")),
        ("unpinned actions", ("pinned", "commit sha")),
    ],
)
def test_o9_b20_security_doc_names_each_threat(threat: str, words: tuple[str, ...]) -> None:
    section = _section(_text(DOC), "## Threats and mitigations").lower()
    for word in words:
        assert word in section, f"{threat}: {word!r} is not in the threats section"


def test_o9_b20_security_doc_says_what_is_not_covered() -> None:
    section = _section(_text(DOC), "## What is not covered").lower()
    for word in ("sandbox: none", "forged", "description", ".github/workflows"):
        assert word in section, f"{word!r} is not in the section on what is not covered"


def test_o9_b20_security_doc_links_resolve_and_name_the_workflows() -> None:
    text = _text(DOC)
    assert ANALYSE in text and COMMENT in text
    targets = LINK.findall(text)
    assert "../SECURITY.md" in targets, "no link to the vulnerability reporting policy"
    for target in targets:
        if target.startswith(("https://", "#")):
            continue
        assert "://" not in target and not target.startswith("mailto:"), target
        assert (ROOT / DOC).parent.joinpath(target.split("#")[0]).exists(), f"broken link {target}"
    assert not EMAIL.search(text), "the document holds an email address"
    lowered = text.lower()
    assert "co-authored-by" not in lowered and "generated with" not in lowered
