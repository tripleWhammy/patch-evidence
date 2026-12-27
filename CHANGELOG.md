# Changelog

This file follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.1.2]

### Fixed

- A run no longer calls `git worktree prune` on the repository it analyses. It removes only the
  worktrees this tool made. Before, it also dropped any other worktree whose folder was missing,
  for example on an unmounted disk, and could delete one that another process was still creating.

## [0.1.1]

### Fixed

- A mutant now counts as killed only when a test that passed on the unchanged head fails, or can no
  longer be collected. In 0.1.0 a test that always failed counted as catching every mutant it
  covered, so the mutation score could be too high, up to 100. Scores from 0.1.0 for a head with
  failing tests should be measured again.
- When the tests cannot be started for a mutant, the mutation check is an error. It counted as a
  kill.

### Removed

- `docs/prior-art.md`. The comparison with other tools is in `README.md`.

## [0.1.0]

### Added

- `patch-evidence run`, which checks a head revision against its base, plus `patch-evidence render`
  and `patch-evidence explain`.
- Checks for changed units, test changes, fail-to-pass tests, changed-line coverage, mutation of
  changed lines and differences in behaviour, for Python and pytest.
- `evidence.json` with a digest of its content, a short `evidence.md` and SARIF output.
- `.patch-evidence.yml`, read from the base revision, with `fail_on` rules.
- A container sandbox for the analysed code.
- Two GitHub actions with example workflows: one analyses a pull request, one publishes the
  report as a comment or in the description.
- Two evals: seeded bugs and historical replay.
