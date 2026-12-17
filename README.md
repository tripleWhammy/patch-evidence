# patch-evidence

patch-evidence runs the code and the tests of a pull request's base and head revisions and reports
what it measured, with no model in the loop. It is for maintainers of Python projects tested with
pytest who want evidence about a change before they review it.

Status: alpha. There is no release yet; the first will be 0.1.0. Python and pytest only.

## What is patch-evidence?

patch-evidence is a command line tool, with two GitHub actions around it, that runs six checks on a
pull request and writes what each one measured to `evidence.json` and a short `evidence.md`. Every
check can say what it measures:

```sh
uv run patch-evidence explain mutation.changed_lines
```

```text
mutation.changed_lines
Measures: How many small mutant changes to the changed lines the tests catch, and which survive.
Statuses:
  pass: The mutation score meets the threshold, if one is set.
  warn: Some mutants survive the tests, and mutation_score_below is not set.
  fail: The mutation score is under the mutation_score_below threshold.
  skipped: The stage is disabled, not available or out of time budget.
  error: The mutants could not be run; the reason is in the evidence.
fail_on: mutation_score_below
```

## What it checks

| Check | What it measures |
|---|---|
| `diff.units` | The functions, methods and classes the change touches. |
| `tests.delta` | Which tests newly fail on head, which are fixed and which are flaky. |
| `tests.fail_to_pass` | Whether each new or changed test fails on base and passes on head. |
| `coverage.changed_lines` | The share of changed lines that the tests run. |
| `mutation.changed_lines` | How many small deliberate faults in the changed lines the tests catch. |
| `differential.behaviour` | Whether changed functions give other results on head for generated input. |

A run writes two files to `patch-evidence-out/`: `evidence.json`, the full record with a digest of
its content, and `evidence.md`, a summary of 40 lines or fewer.

## Install

You need `git`, [uv](https://docs.astral.sh/uv/) and Python 3.11 or later. patch-evidence is not on
PyPI yet: install it from a clone, as the quick start below does. The analysed project's
dependencies must be installable, either through `install_command` in its
[config](docs/config.md) or already in the tool's environment.

## Quick start

Replace `../your-project` with the path of the repository to analyse.

```sh
git clone https://github.com/tripleWhammy/patch-evidence.git
cd patch-evidence
uv sync --frozen
uv run patch-evidence run --path ../your-project --base origin/main --head HEAD
```

This command runs the analysed project's code on your machine without a container. Only do that
with code you trust; otherwise use the container sandbox described in the
[quick start guide](docs/quickstart.md).

## Does it point at a regression?

In the seeded-bugs eval it named the regressed unit in 10 of 10 cases, on 9 December 2026. Each
case is a small library with one planted regression; you can run the eval from a clone:

```sh
uv run python -m evals.seeded_bugs.harness
```

Those cases were written for this tool, so the score does not say how often it finds bugs in
other projects. The second eval, a replay of merged pull requests from other projects, has not
been run yet. [Evals](docs/evals.md) has both.

## How does it compare to other tools?

No open tool found in a survey on 5 December 2026 combines fail-to-pass tests, changed-line
coverage, line-scoped mutation and base-versus-head differential testing in one report; for any
one of those jobs on its own, one of the tools below may be the better choice.

| Tool | The better choice when | patch-evidence fits when |
|---|---|---|
| [diff-cover](https://github.com/Bachmann1234/diff_cover) | You only want the coverage of the changed lines, from the coverage report you already make. It is mature. | You also want to know whether the tests would catch a fault in those lines. |
| [mutmut](https://github.com/boxed/mutmut) | You want mutation testing of a whole Python project. | You want mutants only in the lines a pull request changed, which mutmut does not document. |
| [agent-acceptance](https://github.com/KlldYKG/agent-acceptance) | Its two checks are enough: added tests on base and head, and sampled mutants on the changed files. | You also want changed-line coverage, differential testing and a report digest, and a design that never uses `pull_request_target`. |
| [CodeRabbit Verify](https://www.coderabbit.ai/blog/introducing-coderabbit-verify) | You want a hosted service that writes and runs test scenarios for the affected behaviour. | You want open, deterministic checks that run on your own runners, with no model choosing what to test. |
| [Vouch](https://github.com/mitchellh/vouch), [Good Egg](https://github.com/2ndSetAI/good-egg) | Your question is who may open a pull request, or how much to trust its author. | Your question is what the change does. |

This comparison comes from each project's documentation, not from running the tools side by side.
[Prior art](docs/prior-art.md) has the sources and the date they were read.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | The command completed, whatever the check statuses. |
| `1` | The report breaks a `fail_on` rule. |
| `2` | The tool could not do what was asked, for example a bad argument or config. |

## Documentation

- [Quick start](docs/quickstart.md)
- [Configuration](docs/config.md)
- [Privacy](docs/privacy.md)
- [Evals](docs/evals.md)
- [Security model](docs/security.md)
- [Prior art](docs/prior-art.md)
- [Contributing](CONTRIBUTING.md)
- [Code of conduct](CODE_OF_CONDUCT.md)
- [AI policy](AI_POLICY.md)
- [Security policy](SECURITY.md)
- [Changelog](CHANGELOG.md)
- [Citation](CITATION.cff)
- [Licence](LICENSE)

## Licence

[Apache-2.0](LICENSE)
