# Quick start

## Run it locally

Install from a clone, as in the [README](../README.md), and run these from the clone.

Analyse a checkout. The head is compared with its merge base with the base ref:

```sh
uv run patch-evidence run --path ../your-project --base origin/main --head HEAD --out patch-evidence-out
```

Print a saved report as `md`, `json` or `sarif`:

```sh
uv run patch-evidence render --in patch-evidence-out/evidence.json --format md
```

Ask what a check measures, when it gets each status and which `fail_on` key applies:

```sh
uv run patch-evidence explain tests.fail_to_pass
```

`--sandbox` chooses where the analysed code runs:

- `none`: on your machine, as your user, with the network on. Environment variables whose names
  look like secrets are removed, but this is not isolation.
- `container`: in a Docker or Podman container, with the network cut after the install. It needs
  `--sandbox-image`, and the run ends with exit code 2 without a runtime or an image.
- `auto` (the default): a container when a runtime is found and `--sandbox-image` is given,
  otherwise `none`.

A report made without a container says so: its `evidence.json` holds `"sandbox": "none"`.

To build the sandbox image from the clone and use it:

```sh
docker build -f action/analyze/Dockerfile --build-arg "UID=$(id -u)" -t patch-evidence-sandbox:local .
uv run patch-evidence run --path ../your-project --sandbox container --sandbox-image patch-evidence-sandbox:local
```

When `install_command` is set (see [configuration](config.md)), each revision is installed into
its own virtual environment first, so the command should install the project and pytest.

## Read the report

`evidence.md` is the summary; `evidence.json` holds the evidence behind it. The report always
lists seven checks:

| Check | Evidence |
|---|---|
| `diff.units` | Changed source files and the units in them. |
| `tests.delta` | New failures, fixed tests, flaky tests, tests added and removed. |
| `tests.fail_to_pass` | A verdict for each new or changed test. |
| `coverage.changed_lines` | Percentage of changed lines run, and the lines no test runs. |
| `mutation.changed_lines` | Mutants killed and survived, and where the survivors are. |
| `differential.behaviour` | Functions that diverged, with example inputs and outputs. |
| `properties.proposed` | Reserved for a later version; always skipped. |

Each check has one status:

| Status | Meaning |
|---|---|
| `pass` | The check ran and found nothing to report. |
| `warn` | The check found something worth reading. It does not fail the run. |
| `fail` | A `fail_on` rule from the config was broken. Nothing else produces this status. |
| `skipped` | The check did not run; `reason` says why. |
| `error` | The tool could not run the check; `reason` says why. |

The overall status is the worst one, in the order `fail`, `error`, `warn`, `pass`, `skipped`.
An `error` does not change the exit code: the run still exits 0 unless a rule was broken.

## Run it on pull requests

Copy both example workflows into the `.github/workflows/` folder of your repository:

- [patch-evidence-analyze.yml](../examples/workflows/patch-evidence-analyze.yml) runs on
  `pull_request`. It runs the pull request's code in the container sandbox with a read-only token
  and no secret, and uploads the report as an artefact.
- [patch-evidence-comment.yml](../examples/workflows/patch-evidence-comment.yml) runs after the first
  one succeeds. It holds the write token, treats the artefact as hostile data and never runs pull
  request code.

They are separate so that code from a pull request never runs in a job that can write to your
repository. The actions they use are pinned to commits marked `unreleased`.

The comment workflow posts one comment and one check run. To put the report in the pull request
description instead, set `publish: description` in the comment workflow and add this marker pair
to the description:

```markdown
<!-- patch-evidence:start -->
<!-- patch-evidence:end -->
```

Only the text between the markers is replaced. Without the pair the description is not edited.
