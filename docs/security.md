# Security model

patch-evidence runs a pull request's code and tests, then publishes numbers about them on that pull
request. Running untrusted code and writing to the repository are split between two workflows
that share nothing but a data file. This page says what each side may do, what the tool checks,
and what it does not protect against. To report a vulnerability, follow the
[security policy](../SECURITY.md).

The two example workflows are
[`examples/workflows/patch-evidence-analyze.yml`](../examples/workflows/patch-evidence-analyze.yml) and
[`examples/workflows/patch-evidence-comment.yml`](../examples/workflows/patch-evidence-comment.yml).
They call the composite actions in [`action/analyze`](../action/analyze/action.yml) and
[`action/comment`](../action/comment/action.yml).

## Assets

- The repository's write token: the `GITHUB_TOKEN` of the comment workflow, which may write
  pull request comments, pull request descriptions and check runs.
- The repository's secrets. patch-evidence needs none and reads none.
- What patch-evidence writes on a pull request: one comment (or one marked section of the
  description, with `publish: description`) and one check run named after the tool.
- The maintainer's trust in the numbers: a comment that says tests, coverage or mutants passed
  when they did not is a harm in itself, because it is used to decide whether to merge.

## Trust boundaries

1. **The analyse workflow is untrusted.** It runs on `pull_request`, checks out the pull
   request's head and runs its code and tests. The pull request can also edit this workflow file,
   so anything this side produces may have been written by the pull request's author. It holds a
   read-only token, no secret, and nothing it does can write to the repository.
2. **The artefact is data crossing the boundary.** The analyse workflow uploads an artefact named
   `patch-evidence` with three files: `evidence.json`, `evidence.md` and `pr_number`. Every byte of
   it is treated as hostile by the other side.
3. **The comment workflow is trusted.** It runs on `workflow_run` after the analyse workflow
   completes, from the workflow file on the default branch, and holds a token with
   `checks: write` and `pull-requests: write`. It runs only code pinned by commit sha: the
   download action and the patch-evidence comment action. It has no checkout step, runs no `git`
   command, and never runs anything the pull request wrote.

## Threats and mitigations

### Fork pull requests

A pull request from a fork runs the analyse workflow under `pull_request`. GitHub gives such a run
a read-only token and passes no secret to the job. The workflow also asks for no more than
`contents: read`, checks out with `persist-credentials: false`, and hands no token to any step, so
even a pull request from a branch of the same repository gets nothing to steal.

### Pwn requests

A pwn request is a privileged workflow that checks out and runs a pull request's code.
`pull_request_target` is never used, in the workflows, the actions or their comments. The workflow
with a write token has no checkout and no `git` command: it downloads the artefact to a folder
under `runner.temp`, outside the workspace, installs patch-evidence from the pinned action's own
commit, and runs it with `python -I`, so neither the working directory nor `PYTHON*` variables
reach the import path. The artefact folder is passed only as an argument; nothing in it is listed,
sourced or executed.

### Artefact poisoning

The publisher opens exactly two files of the artefact, `evidence.json` and `pr_number`. Each is
checked with `lstat` first and refused unless it is a regular file (no symlink) of at most
1,000,000 bytes; no more than one byte past that limit is ever read. `evidence.json` must be valid
UTF-8 JSON, an object, and match the schema `schema/evidence-v1.json`; its `report_digest` must
equal the digest recomputed from the report. The `evidence.md` in the artefact is never read: the
comment is re-rendered by trusted code from the checked JSON, and a body over 65,536 characters is
refused. Any failure rejects the whole report with one log line and no write call.

### Markdown and HTML injection

Every string that comes from the analysed repository (paths, test ids, unit names, reprs, config
values) is cut to 500 characters before it enters a report, and escaped before it enters Markdown:
`&`, `<` and `>` become HTML entities, Markdown punctuation is escaped with a backslash, and
whitespace runs, newlines included, become one space, so a value cannot open a tag, a link or a new
table row. The comment has a 40-line cap: table rows are dropped to fit, never the summary or footer. The
"Full JSON" link is shown only for an `https://` URL of safe characters. The check run summary is
escaped the same way. A comment that a person wrote is never adopted or edited, even when it
carries the tool's marker.

### Pull request number spoofing

Fork runs leave `workflow_run.pull_requests` empty, so the number travels in the artefact's
`pr_number` file and is checked. It must be one to ten ASCII digits with no leading zero, and must
equal the report's `pr` when that is set. The report's `head_sha` must equal the head sha of the
analysed workflow run, and the pull request named by `pr_number` must have that same head sha on
GitHub. Otherwise the report is rejected as stale or foreign before anything is written, so a run
cannot post onto another pull request.

### Config tampering

`.patch-evidence.yml` is read from the base revision (the merge base of the base and head shas) with
`git`, never from the pull request's tree, so a pull request cannot relax its own `fail_on` rules,
budgets or source folders. The analyse action's `config` input is empty by default, which keeps
that behaviour.

### Self-vouching

The Vouch line reads `VOUCHED.td` from the base revision's checkout. A pull request that adds its
author to that file, or removes a denouncement, changes nothing in its own report.

### Network exfiltration

The analyse action runs every command of the pull request's code inside one container started from
the digest-pinned sandbox image. Dependencies install with the network on; the container's network
is then disconnected after install and before any test runs. If the disconnect fails, the sandbox
refuses every later command, so analysed code never runs after a failed cut. The action always
passes `--sandbox container`: with no container runtime the CLI exits 2 and nothing runs.

### Token leakage

Every command the sandbox runs gets a scrubbed environment: each variable whose name contains
`TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `CREDENTIAL`, `API_KEY`, `PRIVATE_KEY`, `ACCESS_KEY` or
`SSH_AUTH` is removed, and the container receives nothing else from the host unless passed. On the
trusted side only the publish step gets `GITHUB_TOKEN`; the install step has no token. The
publisher never prints the token and replaces it with `***` in error messages.

### Unpinned actions

Every `uses:` in the actions and the example workflows is pinned to a full 40-character commit sha,
with the tag in a trailing comment, and the sandbox image is pinned to a `sha256` digest. A moved
tag therefore cannot change what runs. The repository's tests check every workflow and action file
for this, and for the other rules on this page: no `pull_request_target`, no secret, no expression
inside a `run:` script, and no write permission next to a checkout.

## What is not covered

- **`sandbox: none`.** With `--sandbox none`, or `auto` when no container runtime or image is
  found, the code runs as a subprocess on the host with a scrubbed environment only: files and the
  network stay open. The report says so in its `sandbox` field. What to do: run untrusted pull
  requests only through the analyse action, which always uses the container, or on a disposable
  runner.
- **A forged report.** A pull request can edit the analyse workflow under `.github/workflows` and
  upload any schema-valid report, with a correct digest, for its own number and head sha. The
  digest proves integrity, not origin, so the comment on that pull request can be untrue. It cannot
  reach another pull request. What to do: review every change to `.github/workflows` and to the
  pinned actions before trusting the comment, and require approval for workflow runs from outside
  contributors in the repository's Actions settings.
- **The description's lost-update window.** With `publish: description`, GitHub has no
  conditional update for a pull request body. An edit the author saves between the publisher's
  read and its write, one request apart, is overwritten. What to do: recover the text from the
  description's edit history; the check run and `evidence.json` are the record.
- **Two publishers at once.** Two runs that publish at the same moment can each create a comment;
  later runs update the older one. The comment workflow queues runs per head sha to avoid this.
  What to do: delete the extra comment if one appears.
- **The container boundary itself.** Isolation from the host relies on Docker or Podman. What to
  do: use disposable hosted runners for the analyse workflow.
