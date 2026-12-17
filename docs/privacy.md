# Privacy

## What patch-evidence sends

- There is no telemetry.
- No LLM or other model is called in this version. The `--llm` flag and the `llm` config key do
  not change that.
- `patch-evidence run` contacts no service. Only the analysed repository's own `install_command`
  may download things. A container runtime may also pull the image you name with
  `--sandbox-image` if it is not already on the machine.
- The comment action sends the report to the GitHub API of the same repository only.

The analysed code and its tests are run, and what they do is up to them. In a container the
network is cut after the install. Without a container nothing blocks their network access. See
the [quick start](quickstart.md).

The example workflows also use GitHub itself: the analyse workflow uploads the report as an
artefact of the run, and both actions install the tool and its dependencies on the runner.

## What a report holds

`evidence.json` can hold file paths, test names and printed values of the analysed code, such as
the inputs and outputs of functions that behaved differently. `evidence.md` and the published
comment are made from it. Read a report before sharing it, and do not run the tool on tests that
use real secrets or personal data.
