"""Bead B18, the analyse action and its example workflow."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = "action/analyze/action.yml"
DOCKERFILE = "action/analyze/Dockerfile"
WORKFLOW = "examples/workflows/patch-evidence-analyze.yml"
PINNED = re.compile(r"^[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}$")
OWN_ACTION = re.compile(r"^tripleWhammy/patch-evidence/action/analyze@[0-9a-f]{40}$")
INPUTS = ("base", "head", "config", "image", "out")


def _text(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), f"{rel} does not exist"
    return path.read_text(encoding="utf-8")


def _yaml(rel: str) -> dict[Any, Any]:
    loaded = yaml.safe_load(_text(rel))
    assert isinstance(loaded, dict), f"{rel} is not a YAML mapping"
    return cast(dict[Any, Any], loaded)


def _triggers(workflow: dict[Any, Any]) -> set[str]:
    """The trigger names. PyYAML reads the bare key `on` as the boolean True (YAML 1.1)."""
    on: Any = workflow["on"] if "on" in workflow else workflow.get(True)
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


def _with(step: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], step.get("with") or {})


def _index(steps: list[dict[str, Any]], pattern: str) -> int:
    found = [i for i, step in enumerate(steps) if re.match(pattern, str(step.get("uses", "")))]
    assert len(found) == 1, f"expected exactly one step using {pattern}, found {len(found)}"
    return found[0]


def _instructions() -> list[tuple[str, str]]:
    """The Dockerfile as (INSTRUCTION, arguments) pairs, continuation lines joined."""
    joined = re.sub(r"\\\r?\n", " ", _text(DOCKERFILE))
    pairs: list[tuple[str, str]] = []
    for line in joined.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            word, _, rest = stripped.partition(" ")
            pairs.append((word.upper(), " ".join(rest.split())))
    return pairs


def test_o9_ac13_analyse_workflow_is_pull_request_only_read_only_and_without_secrets() -> None:
    raw = _text(WORKFLOW)
    workflow = _yaml(WORKFLOW)
    assert _triggers(workflow) == {"pull_request"}
    assert workflow.get("permissions") == {"contents": "read"}
    for name, job in _jobs(workflow).items():
        assert "permissions" not in job, f"job {name} sets its own permissions"
    assert "secrets." not in raw
    assert not re.search(r"\bsecrets\s*[\[:]", raw), "no secrets context in any spelling"
    assert "github.token" not in raw


@pytest.mark.parametrize("rel", [WORKFLOW, ACTION, DOCKERFILE])
def test_o9_b18_no_privileged_trigger_or_secret_in_any_file(rel: str) -> None:
    raw = _text(rel)
    assert "pull_request_target" not in raw
    assert "secrets." not in raw
    assert "github.token" not in raw


def test_o9_b18_workflow_name_and_bounded_job() -> None:
    workflow = _yaml(WORKFLOW)
    assert workflow.get("name") == "patch-evidence-analyze"
    jobs = _jobs(workflow)
    assert len(jobs) == 1
    for name, job in jobs.items():
        assert str(job.get("runs-on", "")).startswith("ubuntu-"), f"job {name}: runs-on"
        minutes = job.get("timeout-minutes")
        assert isinstance(minutes, int) and 0 < minutes <= 30, f"job {name}: timeout-minutes"


def test_o9_b18_workflow_checkout_has_full_history_and_keeps_no_credentials() -> None:
    steps = _workflow_steps()
    checkout = _with(steps[_index(steps, r"actions/checkout@")])
    assert checkout.get("fetch-depth") == 0
    assert checkout.get("persist-credentials") is False


def test_o9_b18_every_action_reference_is_pinned_to_a_commit_sha() -> None:
    used = [str(s["uses"]) for s in _workflow_steps() + _action_steps() if "uses" in s]
    assert len(used) >= 3, "the workflow needs checkout, the analyse action and an upload"
    for reference in used:
        assert PINNED.match(reference), f"{reference} is not pinned to a 40-hex commit sha"


def test_o9_b18_workflow_passes_event_shas_and_an_out_folder_outside_the_workspace() -> None:
    steps = _workflow_steps()
    checkout = _index(steps, r"actions/checkout@")
    own = _index(steps, OWN_ACTION.pattern)
    upload = _index(steps, r"actions/upload-artifact@")
    assert checkout < own < upload
    given = _with(steps[own])
    assert given.get("base") == "${{ github.event.pull_request.base.sha }}"
    assert given.get("head") == "${{ github.event.pull_request.head.sha }}"
    assert given.get("out") == "${{ runner.temp }}/patch-evidence-out"


def test_o9_b18_workflow_uploads_exactly_the_three_files() -> None:
    steps = _workflow_steps()
    upload = _with(steps[_index(steps, r"actions/upload-artifact@")])
    assert upload.get("name") == "patch-evidence"
    assert upload.get("if-no-files-found") == "error"
    lines = str(upload.get("path", "")).splitlines()
    paths = sorted(line.strip() for line in lines if line.strip())
    out = "${{ runner.temp }}/patch-evidence-out"
    assert paths == [f"{out}/evidence.json", f"{out}/evidence.md", f"{out}/pr_number"]


def test_o9_b18_action_is_composite_with_exactly_the_five_inputs() -> None:
    action = _yaml(ACTION)
    assert isinstance(action.get("name"), str) and isinstance(action.get("description"), str)
    assert cast(dict[str, Any], action.get("runs") or {}).get("using") == "composite"
    inputs = cast(dict[str, dict[str, Any]], action.get("inputs") or {})
    assert set(inputs) == set(INPUTS)
    for name, spec in inputs.items():
        assert str(spec.get("description", "")).strip(), f"input {name} has no description"
    assert inputs["base"].get("required") is True
    assert inputs["head"].get("required") is True
    assert inputs["out"].get("default") == "patch-evidence-out"
    for name in ("config", "image"):
        assert not inputs[name].get("required")
        assert inputs[name].get("default", "") == ""


def test_o9_b18_action_scripts_take_every_value_from_env() -> None:
    steps = _action_steps()
    runs = [step for step in steps if "run" in step]
    assert runs, "the action runs nothing"
    for step in runs:
        assert step.get("shell") == "bash"
        assert "${{" not in str(step["run"]), "a run script must not interpolate an expression"
    env_values = [str(v) for s in steps for v in cast(dict[str, Any], s.get("env") or {}).values()]
    for name in INPUTS:
        assert any(f"inputs.{name}" in value for value in env_values), f"{name} not in any env"
    assert not re.search(r"\b(curl|wget|sudo)\b", _scripts(steps))


def test_o9_b18_action_writes_the_pr_number_from_the_event() -> None:
    steps = _action_steps()
    carriers = [
        step
        for step in steps
        if any(
            "github.event.pull_request.number" in str(value)
            for value in cast(dict[str, Any], step.get("env") or {}).values()
        )
    ]
    assert carriers, "no step receives the pull request number through env"
    assert "pr_number" in _scripts(carriers)


def test_o9_b18_action_installs_the_pinned_copy_and_builds_the_image() -> None:
    scripts = _scripts(_action_steps())
    assert "GITHUB_ACTION_PATH" in scripts
    assert "-m venv" in scripts and "RUNNER_TEMP" in scripts
    assert "pip install" in scripts
    assert "docker build" in scripts
    assert "Dockerfile" in scripts
    assert re.search(r"--build-arg\s+\"?UID=", scripts), "the runner's uid is not passed"
    assert "patch-evidence-sandbox:local" in scripts


def test_o9_b18_action_runs_the_cli_in_the_container_sandbox() -> None:
    scripts = _scripts(_action_steps())
    assert re.search(r"patch-evidence\"?\s+run\b", scripts), "the CLI is not run"
    assert re.search(r"--sandbox\s+container\b", scripts)
    assert not re.search(r"--sandbox\s+(auto|none)\b", scripts)
    for flag in ("--sandbox-image", "--base", "--head", "--out", "--pr", "--repo", "--config"):
        assert flag in scripts, f"{flag} is not passed"
    assert "GITHUB_REPOSITORY" in scripts


def test_o9_b18_dockerfile_starts_from_one_digest_pinned_image() -> None:
    instructions = _instructions()
    assert instructions[0][0] == "FROM"
    assert re.fullmatch(r"python:3\.12-slim@sha256:[0-9a-f]{64}", instructions[0][1])
    assert [word for word, _ in instructions].count("FROM") == 1


def test_o9_b18_dockerfile_runs_as_a_non_root_user() -> None:
    instructions = _instructions()
    assert any(word == "ARG" and rest.split("=")[0] == "UID" for word, rest in instructions)
    users = [rest for word, rest in instructions if word == "USER"]
    assert users, "the Dockerfile has no USER instruction"
    assert users[-1].split(":")[0] not in ("root", "0")


def test_o9_b18_dockerfile_fetches_nothing_unpinned_and_holds_no_secret() -> None:
    instructions = _instructions()
    words = {word for word, _ in instructions}
    assert "ADD" not in words
    assert "ENTRYPOINT" not in words
    lowered = _text(DOCKERFILE).lower()
    for banned in ("curl", "wget", "secret", "token", "password", "credential"):
        assert banned not in lowered, f"the Dockerfile mentions {banned!r}"


def test_o9_b18_dockerfile_installs_git_pytest_and_the_tool() -> None:
    instructions = _instructions()
    runs = " ".join(rest for word, rest in instructions if word == "RUN")
    copies = " ".join(rest for word, rest in instructions if word == "COPY")
    installs = re.findall(r"apt-get install[^&;|]*", runs)
    assert any(
        "--no-install-recommends" in command and re.search(r"\sgit(\s|$)", command)
        for command in installs
    ), "git is not installed with apt-get install --no-install-recommends"
    for source in ("pyproject.toml", "src", "schema"):
        assert re.search(rf"(^|[\s/]){re.escape(source)}(/|\s|$)", copies), f"{source} not copied"
    assert "pip install" in runs and "--no-cache-dir" in runs
    assert re.search(r"\bpytest==\d", runs), "pytest is not pinned"
