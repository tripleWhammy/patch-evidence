"""Bead B27, the comment action and its example workflow."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = "action/comment/action.yml"
WORKFLOW = "examples/workflows/patch-evidence-comment.yml"
PINNED = re.compile(r"^[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}$")
DOWNLOAD = r"actions/download-artifact@[0-9a-f]{40}$"
OWN_ACTION = r"tripleWhammy/patch-evidence/action/comment@[0-9a-f]{40}$"
ARTEFACT_DIR = "${{ runner.temp }}/patch-evidence"
INPUTS = ("artifact-dir", "head-sha", "github-token", "publish", "json-url")
BANNED_TEXT = (
    "pull_request_target",
    "secrets.",
    "checkout",
    "refs/pull",
    "head_branch",
    "head_repository",
    "git fetch",
    "git clone",
    "git pull",
)


def _text(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), f"{rel} does not exist"
    return path.read_text(encoding="utf-8")


def _yaml(rel: str) -> dict[Any, Any]:
    loaded = yaml.safe_load(_text(rel))
    assert isinstance(loaded, dict), f"{rel} is not a YAML mapping"
    return cast(dict[Any, Any], loaded)


def _on(workflow: dict[Any, Any]) -> Any:
    """The `on:` block. PyYAML reads the bare key `on` as the boolean True (YAML 1.1)."""
    return workflow["on"] if "on" in workflow else workflow.get(True)


def _triggers(workflow: dict[Any, Any]) -> set[str]:
    on: Any = _on(workflow)
    if isinstance(on, str):
        return {on}
    if isinstance(on, (list, dict)):
        return {str(name) for name in cast(Any, on)}
    return set()


def _jobs(workflow: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict) and jobs, "the workflow has no jobs"
    return cast(dict[str, dict[str, Any]], jobs)


def _workflow_steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for job in _jobs(_yaml(WORKFLOW)).values():
        steps.extend(cast(list[dict[str, Any]], job.get("steps") or []))
    return steps


def _action_steps() -> list[dict[str, Any]]:
    runs = cast(dict[str, Any], _yaml(ACTION).get("runs") or {})
    steps = cast(list[dict[str, Any]], runs.get("steps") or [])
    assert steps, "the action has no steps"
    return steps


def _scripts(steps: list[dict[str, Any]]) -> str:
    return "\n".join(str(step["run"]) for step in steps if "run" in step)


def _calls(scripts: str, *commands: str) -> bool:
    """Whether a script line that is not a comment runs one of the commands."""
    code = "\n".join(line for line in scripts.splitlines() if not line.lstrip().startswith("#"))
    return bool(re.search(rf"(^|[\s;&|(])({'|'.join(commands)})(\s|$)", code, flags=re.MULTILINE))


def _with(step: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], step.get("with") or {})


def _env(step: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], step.get("env") or {})


def _two_steps() -> tuple[dict[str, Any], dict[str, Any]]:
    steps = _workflow_steps()
    assert len(steps) == 2, "the comment job has exactly a download step and the action step"
    assert re.match(DOWNLOAD, str(steps[0].get("uses", ""))), "step 1 is not the pinned download"
    assert re.match(OWN_ACTION, str(steps[1].get("uses", ""))), "step 2 is not the comment action"
    return steps[0], steps[1]


def _token_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        step
        for step in steps
        if any("inputs.github-token" in str(value) for value in _env(step).values())
    ]


def test_o9_ac14_comment_workflow_never_checks_out_or_runs_the_artefact() -> None:
    workflow = _yaml(WORKFLOW)
    assert _triggers(workflow) == {"workflow_run"}
    for rel in (WORKFLOW, ACTION):
        lowered = _text(rel).lower()
        for banned in BANNED_TEXT:
            assert banned not in lowered, f"{rel} contains {banned!r}"
    # The workflow itself runs no script at all: it downloads, then calls the pinned action.
    download, _ = _two_steps()
    assert all("run" not in step for step in _workflow_steps())
    assert _with(download).get("path") == ARTEFACT_DIR, (
        "the artefact must land outside the workspace"
    )
    # Inside the action the artefact folder is only ever the value of `--artifact-dir`.
    steps = _action_steps()
    scripts = _scripts(steps)
    assert not _calls(scripts, "git", "eval", "source"), "a script calls git, eval or source"
    names = {
        key
        for step in steps
        for key, value in _env(step).items()
        if "inputs.artifact-dir" in str(value)
    }
    assert names, "the artefact folder does not reach any script through env"
    for name in names:
        uses = list(re.finditer(rf"\$\{{?{re.escape(name)}\b\}}?", scripts))
        assert uses, f"${name} is never used"
        for use in uses:
            before = scripts[: use.start()].rstrip('"').rstrip()
            assert before.endswith(("--artifact-dir", "--artifact-dir=")), (
                f"${name} is used for something other than --artifact-dir"
            )
    assert re.search(r"-I\s+-m\s+patch_evidence\.(comment|description)\b", scripts)


def test_o9_b27_workflow_listens_for_completed_analyse_runs() -> None:
    workflow = _yaml(WORKFLOW)
    assert workflow.get("name") == "patch-evidence-comment"
    on: Any = _on(workflow)
    assert isinstance(on, dict), "`on` must be a mapping"
    trigger = cast(dict[str, Any], on).get("workflow_run")
    assert isinstance(trigger, dict)
    assert cast(dict[str, Any], trigger).get("workflows") == ["patch-evidence-analyze"]
    assert cast(dict[str, Any], trigger).get("types") == ["completed"]


def test_o9_b27_workflow_job_only_handles_successful_pull_request_runs() -> None:
    jobs = _jobs(_yaml(WORKFLOW))
    assert len(jobs) == 1
    for name, job in jobs.items():
        condition = " ".join(str(job.get("if", "")).split())
        assert "github.event.workflow_run.event == 'pull_request'" in condition, name
        assert "github.event.workflow_run.conclusion == 'success'" in condition, name
        assert "&&" in condition and "||" not in condition, name
        assert str(job.get("runs-on", "")).startswith("ubuntu-"), f"job {name}: runs-on"
        minutes = job.get("timeout-minutes")
        assert isinstance(minutes, int) and 0 < minutes <= 10, f"job {name}: timeout-minutes"


def test_o9_b27_workflow_permissions_are_exactly_the_three() -> None:
    workflow = _yaml(WORKFLOW)
    assert workflow.get("permissions") == {
        "actions": "read",
        "checks": "write",
        "pull-requests": "write",
    }
    for name, job in _jobs(workflow).items():
        assert "permissions" not in job, f"job {name} sets its own permissions"


def test_o9_b27_workflow_serialises_runs_for_one_head_sha() -> None:
    concurrency = _yaml(WORKFLOW).get("concurrency")
    assert isinstance(concurrency, dict), "top-level concurrency is missing"
    settings = cast(dict[str, Any], concurrency)
    assert "${{ github.event.workflow_run.head_sha }}" in str(settings.get("group", ""))
    assert not settings.get("cancel-in-progress")


def test_o9_b27_workflow_downloads_the_artefact_of_the_triggering_run() -> None:
    download, _ = _two_steps()
    given = _with(download)
    assert given.get("name") == "patch-evidence"
    assert given.get("path") == ARTEFACT_DIR
    assert given.get("run-id") == "${{ github.event.workflow_run.id }}"
    assert given.get("github-token") == "${{ github.token }}"


def test_o9_b27_workflow_hands_the_action_the_event_head_sha() -> None:
    _, publish = _two_steps()
    given = _with(publish)
    assert given.get("artifact-dir") == ARTEFACT_DIR
    assert given.get("head-sha") == "${{ github.event.workflow_run.head_sha }}"
    assert given.get("github-token") == "${{ github.token }}"
    assert given.get("publish") == "comment"
    assert given.get("json-url") == "${{ github.event.workflow_run.html_url }}"


def test_o9_b27_every_action_reference_is_pinned_to_a_commit_sha() -> None:
    used = [str(s["uses"]) for s in _workflow_steps() + _action_steps() if "uses" in s]
    assert len(used) >= 2
    for reference in used:
        assert PINNED.match(reference), f"{reference} is not pinned to a 40-hex commit sha"


def test_o9_b27_action_is_composite_with_exactly_the_five_inputs() -> None:
    action = _yaml(ACTION)
    assert isinstance(action.get("name"), str) and isinstance(action.get("description"), str)
    assert cast(dict[str, Any], action.get("runs") or {}).get("using") == "composite"
    inputs = cast(dict[str, dict[str, Any]], action.get("inputs") or {})
    assert set(inputs) == set(INPUTS)
    for name, spec in inputs.items():
        assert str(spec.get("description", "")).strip(), f"input {name} has no description"
    for name in ("artifact-dir", "head-sha", "github-token"):
        assert inputs[name].get("required") is True, f"{name} must be required"
        assert "default" not in inputs[name], f"{name} must have no default"
    assert inputs["publish"].get("default") == "comment"
    assert not inputs["json-url"].get("required")
    assert inputs["json-url"].get("default", "") == ""


def test_o9_b27_action_scripts_take_every_value_from_env() -> None:
    steps = _action_steps()
    runs = [step for step in steps if "run" in step]
    assert len(runs) >= 2, "the action needs an install step and a publish step"
    for step in runs:
        assert step.get("shell") == "bash"
        assert "${{" not in str(step["run"]), "a run script must not interpolate an expression"
    env_values = [str(value) for step in steps for value in _env(step).values()]
    for name in INPUTS:
        assert any(f"inputs.{name}" in value for value in env_values), f"{name} not in any env"
    assert not _calls(_scripts(steps), "curl", "wget", "sudo")


def test_o9_b27_action_gives_the_token_to_the_publish_step_only() -> None:
    steps = _action_steps()
    holders = _token_steps(steps)
    assert len(holders) == 1, "exactly one step may receive the token"
    env = _env(holders[0])
    assert env.get("GITHUB_TOKEN") == "${{ inputs.github-token }}"
    script = str(holders[0].get("run", ""))
    assert "patch_evidence." in script
    assert not re.search(r"\bpip\b", script), "the step that holds the token must not install"
    for step in steps:
        if step is not holders[0]:
            assert not any("TOKEN" in key.upper() for key in _env(step)), "a second token holder"


@pytest.mark.parametrize("module", ["patch_evidence.comment", "patch_evidence.description"])
def test_o9_b27_action_runs_the_trusted_module_isolated(module: str) -> None:
    holders = _token_steps(_action_steps())
    assert len(holders) == 1
    script = str(holders[0].get("run", ""))
    assert re.search(rf"-I\s+-m\s+{re.escape(module)}\b", script), f"{module} is not run with -I"
    assert not re.search(rf"(?<!-I )-m\s+{re.escape(module)}\b", script)
    for flag in ("--artifact-dir", "--repo", "--head-sha", "--json-url"):
        assert flag in script, f"{flag} is not passed"
    assert "GITHUB_REPOSITORY" in script
    assert re.search(r"exit 2\b", script), "an unknown publish value must exit 2"


def test_o9_b27_action_installs_the_pinned_copy_into_a_fresh_environment() -> None:
    steps = _action_steps()
    scripts = _scripts(steps)
    assert "-m venv" in scripts and "RUNNER_TEMP" in scripts
    assert "pip install" in scripts
    assert "GITHUB_ACTION_PATH" in scripts
    installers = [step for step in steps if re.search(r"\bpip\b", str(step.get("run", "")))]
    holders = _token_steps(steps)
    assert len(holders) == 1
    position = steps.index(holders[0])
    assert installers and all(steps.index(step) < position for step in installers)
