# Contributing

Thanks for helping with patch-evidence.

## Setup

```sh
uv sync --frozen
```

## Checks

Run all of these before you open a pull request:

```sh
uv run pytest -q tests
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run mypy
```

## Changes

- A change comes with tests.
- CI must be green before review.

## Workflow rules

- Workflows never use `pull_request_target`.
- Every action is pinned to a full commit sha, with the tag in a trailing comment.

## Vulnerabilities

Do not report a vulnerability in an issue. Follow [SECURITY.md](SECURITY.md).
