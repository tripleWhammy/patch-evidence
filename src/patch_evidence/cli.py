"""The `patch-evidence` command line: `run`, `render` and `explain`.

Exit codes: 0 the command completed, whatever the check statuses; 1 a `run` whose report fails a
`fail_on` rule; 2 the tool could not do what was asked.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NoReturn, cast

from patch_evidence import config as config_module
from patch_evidence import explain as explain_module
from patch_evidence import pipeline
from patch_evidence.report import model, render_md, render_sarif, schema
from patch_evidence.sandbox import SandboxError, SandboxMode
from patch_evidence.workspace import GitError

_OVERRIDABLE_RULES = ("new_test_failures", "pre_pass_tests")
_MAX_ERROR = 1000


class _Failure(Exception):
    """The command cannot go on; the message says why."""


class _Parser(argparse.ArgumentParser):
    """A parser that reports a bad argument as one line, without the usage text."""

    def error(self, message: str) -> NoReturn:
        raise _Failure(message)


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="patch-evidence", description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--version", action="version", version=f"patch-evidence {pipeline.tool_version()}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="check a head revision against its base", allow_abbrev=False)
    run.add_argument("--path", default=".", help="the git checkout to analyse")
    run.add_argument("--base", default="origin/main", help="base ref (default: origin/main)")
    run.add_argument("--head", default="HEAD", help="head ref (default: HEAD)")
    run.add_argument("--config", help="config file (default: the base revision's)")
    run.add_argument("--stages", help="comma-separated stages to run")
    run.add_argument("--seed", type=int, default=1337)
    run.add_argument("--out", default="patch-evidence-out", help="output folder")
    run.add_argument("--repo", help="owner/name (default: from the origin remote)")
    run.add_argument("--pr", type=_positive, help="pull request number")
    run.add_argument("--author", help="pull request author (default: from GITHUB_EVENT_PATH)")
    run.add_argument("--llm", action="store_true", help="ask for proposed properties")
    run.add_argument("--sandbox", choices=("auto", "container", "none"), default="auto")
    run.add_argument("--sandbox-image", help="image of the container sandbox")
    run.add_argument(
        "--fail-on",
        action="append",
        default=[],
        choices=_OVERRIDABLE_RULES,
        help="make the run fail on this finding (repeatable)",
    )
    run.add_argument("--test-command", help='test command (default: "python -m pytest")')
    run.add_argument("--timeout", type=float, help="seconds per test run")

    render = sub.add_parser("render", help="print an evidence.json report", allow_abbrev=False)
    render.add_argument("--in", dest="source", required=True, help="the evidence.json to read")
    render.add_argument("--format", required=True, choices=("md", "json", "sarif"))

    explain = sub.add_parser("explain", help="say what a check measures", allow_abbrev=False)
    explain.add_argument("check_id", metavar="CHECK_ID")
    return parser


def _event_author() -> str | None:
    """`pull_request.user.login` of the GitHub event file, or None if it cannot be had."""
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        return None
    try:
        value: object = json.loads(Path(path).read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    for key in ("pull_request", "user", "login"):
        if not isinstance(value, dict):
            return None
        value = cast(dict[str, object], value).get(key)
    return value if isinstance(value, str) and value.isprintable() else None


def _write_outputs(out: Path, files: Mapping[str, str]) -> None:
    """Write every file whole: all to temporary names first, then each moved into place."""
    out.mkdir(parents=True, exist_ok=True)
    written: list[tuple[Path, Path]] = []
    try:
        for name, text in files.items():
            temporary = out / f".{name}.{secrets.token_hex(8)}.tmp"
            written.append((temporary, out / name))
            # Not `tempfile`: its files are private to the owner, and these are meant to be read.
            with temporary.open("x", encoding="utf-8", newline="") as handle:
                handle.write(text)
        for temporary, final in written:
            os.replace(temporary, final)
    finally:
        for temporary, _ in written:
            temporary.unlink(missing_ok=True)


def _run(args: argparse.Namespace) -> int:
    repo = Path(cast(str, args.path))
    base = cast(str, args.base)
    head = cast(str, args.head)
    config_path = cast("str | None", args.config)
    config = (
        config_module.load(Path(config_path))
        if config_path is not None
        else pipeline.load_base_config(repo, base, head)
    )
    stages = cast("str | None", args.stages)
    config = config_module.with_overrides(
        config,
        fail_on=cast(list[str], args.fail_on),
        stages=None if stages is None else [name.strip() for name in stages.split(",")],
        test_command=cast("str | None", args.test_command),
        test_timeout_s=cast("float | None", args.timeout),
    )
    author = cast("str | None", args.author)
    report = pipeline.analyse(
        repo,
        base=base,
        head=head,
        config=config,
        seed=cast(int, args.seed),
        slug=cast("str | None", args.repo),
        pr=cast("int | None", args.pr),
        author=_event_author() if author is None else author,
        llm=cast(bool, args.llm),
        sandbox_mode=cast(SandboxMode, args.sandbox),
        sandbox_image=cast("str | None", args.sandbox_image),
    )
    _write_outputs(
        Path(cast(str, args.out)),
        {"evidence.json": model.dumps(report), "evidence.md": render_md.render(report)},
    )
    summary = cast(dict[str, object], report["summary"])
    print(f"{summary['status']}: {summary['headline']}")
    return pipeline.exit_code(report)


def _read_report(source: Path) -> dict[str, object]:
    # A pipe or a device could block or never end.
    if source.exists() and not source.is_file():
        raise _Failure(f"{source}: not a regular file")
    with source.open("rb") as handle:
        data = handle.read(model.MAX_REPORT_BYTES + 1)
    if len(data) > model.MAX_REPORT_BYTES:
        raise _Failure(f"{source}: larger than {model.MAX_REPORT_BYTES} bytes")
    try:
        report: object = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise _Failure(f"{source}: not JSON: {exc}") from None
    schema.validate(cast(dict[str, object], report))
    return cast(dict[str, object], report)


def _render(args: argparse.Namespace) -> int:
    report = _read_report(Path(cast(str, args.source)))
    form = cast(str, args.format)
    if form == "md":
        text = render_md.render(report)
    elif form == "json":
        text = model.dumps(report)
    else:
        text = json.dumps(render_sarif.render(report), indent=2)
    sys.stdout.write(text.rstrip("\n") + "\n")
    return 0


def _explain(args: argparse.Namespace) -> int:
    check_id = cast(str, args.check_id)
    try:
        text = explain_module.explain(check_id)
    except explain_module.UnknownCheck:
        known = ", ".join(model.CHECK_IDS)
        raise _Failure(f"unknown check {check_id!r}; known: {known}") from None
    sys.stdout.write(text)
    return 0


_COMMANDS = {"run": _run, "render": _render, "explain": _explain}


def _fail(message: str) -> int:
    """One line on standard error. The message can hold text from the repository under analysis."""
    printable = "".join(char if char.isprintable() else " " for char in message)
    print(f"patch-evidence: {model.clip(' '.join(printable.split()), _MAX_ERROR)}", file=sys.stderr)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        return _COMMANDS[cast(str, args.command)](args)
    except SystemExit as exc:  # argparse leaves this way after `--help` and `--version`
        return 0 if exc.code == 0 else 2
    except (
        _Failure,
        config_module.ConfigError,
        GitError,
        schema.SchemaError,
        SandboxError,
        OSError,
    ) as exc:
        return _fail(str(exc))
    except Exception as exc:  # noqa: BLE001 - `main` never raises
        return _fail(f"{type(exc).__name__}: {exc}")
