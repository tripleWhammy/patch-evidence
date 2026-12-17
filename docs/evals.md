# Evals

Two evals measure the tool itself. Run them from the root of a clone after `uv sync --frozen`.
See the [README](../README.md) for what the checks are.

## Seeded bugs

Does the evidence point at a known regression? Ten small libraries each have one planted
regression. A case is flagged when the report names the regressed unit, through a behaviour
divergence or a surviving mutant. Target: at least 60% flagged.

```sh
uv run python -m evals.seeded_bugs.harness
```

The cases run without a container; their code is in
[the fixtures folder](../evals/seeded_bugs/fixtures).

## Historical replay

How often does the strict profile fail a pull request that was merged? It runs merged pull
requests of well-tested projects with `new_test_failures` and `pre_pass_tests` on. Targets: at
most 5% end in `fail`, and 100% stay within the time budget.

```sh
uv run python -m evals.historical_replay.harness --list <file> --sandbox-image <image>
```

The operator supplies the list, in the format of
[prs.example.json](../evals/historical_replay/prs.example.json). It clones those repositories
from GitHub and runs their tests, and those tests run only in a container: give the sandbox
image with `--sandbox-image` on a machine with a container runtime. Without a runtime each pull
request counts as an error, and there is no fall-back to the host.

## Results

| Eval | Target | Result | Run on |
|---|---|---|---|
| Seeded bugs | at least 60% | 100.0% (10/10) | 2026-12-08 |
| Historical replay | at most 5% fail, 100% within budget | not run | - |

The seeded cases were written for this tool, so the score is not a measure of how often it finds
bugs in other projects.
