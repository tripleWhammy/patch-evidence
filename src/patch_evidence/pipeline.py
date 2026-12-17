"""Run the checks on a base and head revision and build the `evidence.json` report."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, cast

from patch_evidence import config as config_module
from patch_evidence import vouch as vouch_module
from patch_evidence import workspace
from patch_evidence.adapters.base import STAGE_CHECKS, RunContext, get_adapter, time_left
from patch_evidence.config import Config
from patch_evidence.report import model
from patch_evidence.report.model import CheckResult, clip
from patch_evidence.sandbox import SandboxError, open_sandbox

if TYPE_CHECKING:
    from patch_evidence.adapters.base import LanguageAdapter
    from patch_evidence.sandbox import SandboxMode

SCHEMA = "https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1"
_WORST = ("fail", "error", "warn", "pass", "skipped")


def tool_version() -> str:
    try:
        return metadata.version("patch-evidence")
    except metadata.PackageNotFoundError:
        return "0.0.0"


NOT_AVAILABLE = "not available"
STAGE_DISABLED = "stage disabled"
BUDGET = "budget"
NO_PROPERTIES = "properties stage not in this version"


def _skipped(check_id: str, reason: str) -> CheckResult:
    return CheckResult(id=check_id, status="skipped", evidence={"reason": reason})


def _run_one(
    ctx: RunContext, adapter: LanguageAdapter, check_id: str, stage_name: str, llm: bool
) -> CheckResult:
    if check_id == "properties.proposed":
        wanted = "properties" in ctx.config.stages or llm
        return _skipped(check_id, NO_PROPERTIES if wanted else STAGE_DISABLED)
    if stage_name not in ctx.config.stages:
        return _skipped(check_id, STAGE_DISABLED)
    if time_left(ctx) <= 0:
        return _skipped(check_id, BUDGET)
    try:
        stage = adapter.check(check_id)
    except SandboxError:
        raise
    except NotImplementedError:
        return _skipped(check_id, NOT_AVAILABLE)
    except Exception as exc:  # noqa: BLE001 - a crashing lookup is that check's error
        return CheckResult(
            id=check_id, status="error", evidence={"reason": clip(f"{type(exc).__name__}: {exc}")}
        )
    if stage is None:
        return _skipped(check_id, NOT_AVAILABLE)
    before = ctx.clock()
    try:
        outcome: object = stage(ctx)
    except SandboxError:
        raise
    except NotImplementedError:
        result = _skipped(check_id, NOT_AVAILABLE)
    except Exception as exc:  # noqa: BLE001 - a crashing stage is that check's error
        result = CheckResult(
            id=check_id, status="error", evidence={"reason": clip(f"{type(exc).__name__}: {exc}")}
        )
    else:
        if not isinstance(outcome, CheckResult):  # pyright: ignore[reportUnnecessaryIsInstance]
            result = CheckResult(
                id=check_id,
                status="error",
                evidence={
                    "reason": clip(
                        f"TypeError: stage returned {type(outcome).__name__}, not a CheckResult"
                    )
                },
            )
        elif outcome.id != check_id:
            result = CheckResult(
                id=check_id,
                status="error",
                evidence={"reason": "stage returned the wrong check id"},
            )
        else:
            result = outcome
    return replace(result, duration_ms=max(0, int((ctx.clock() - before) * 1000)))


def run_checks(
    ctx: RunContext, adapter: LanguageAdapter, *, llm: bool = False
) -> list[CheckResult]:
    done: dict[str, CheckResult] = {}
    for stage_name, check_ids in STAGE_CHECKS.items():
        for check_id in check_ids:
            done[check_id] = _run_one(ctx, adapter, check_id, stage_name, llm)
            if check_id == "tests.delta":
                ctx.sandbox.network_off()
    return [done[check_id] for check_id in model.CHECK_IDS]


def load_base_config(repo: Path, base: str, head: str) -> Config:
    head_sha = workspace.resolve(repo, head)
    base_sha = workspace.merge_base(repo, workspace.resolve(repo, base), head_sha)
    text = workspace.read_at(repo, base_sha, config_module.CONFIG_NAME)
    if text is None:
        return Config()
    return config_module.parse(text)


def analyse(
    repo: Path,
    *,
    base: str,
    head: str,
    config: Config | None = None,
    seed: int = 1337,
    slug: str | None = None,
    pr: int | None = None,
    author: str | None = None,
    llm: bool = False,
    sandbox_mode: SandboxMode = "auto",
    sandbox_image: str | None = None,
    adapter: LanguageAdapter | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    started = clock()
    head_sha = workspace.resolve(repo, head)
    base_sha = workspace.merge_base(repo, workspace.resolve(repo, base), head_sha)
    if config is None:
        config = load_base_config(repo, base, head)
    changes = workspace.changed_files(repo, base_sha, head_sha)
    hunks = workspace.diff_hunks(repo, base_sha, head_sha)
    with ExitStack() as stack:
        base_tree = stack.enter_context(workspace.worktree(repo, base_sha))
        head_tree = stack.enter_context(workspace.worktree(repo, head_sha))
        vouch = vouch_module.vouch_record(base_tree, author)
        sandbox = open_sandbox(sandbox_mode, [base_tree, head_tree], image=sandbox_image)
        stack.callback(sandbox.close)
        chosen = adapter if adapter is not None else get_adapter(config.language)
        ctx = RunContext(
            base_tree=base_tree,
            head_tree=head_tree,
            changes=changes,
            hunks=hunks,
            config=config,
            sandbox=sandbox,
            seed=seed,
            deadline=started + config.budget.total_minutes * 60,
            clock=clock,
        )
        checks = run_checks(ctx, chosen, llm=llm)
        return model.build_report(
            repo=slug or workspace.repo_slug(repo),
            pr=pr,
            base_sha=base_sha,
            head_sha=head_sha,
            seed=seed,
            sandbox=sandbox.kind,
            total_minutes=config.budget.total_minutes,
            used_seconds=max(0, int(clock() - started)),
            checks=checks,
            vouch=vouch,
            tool_version=tool_version(),
        )


def exit_code(report: Mapping[str, object]) -> int:
    summary = report.get("summary")
    if isinstance(summary, Mapping) and cast(Mapping[str, object], summary).get("status") == "fail":
        return 1
    return 0
