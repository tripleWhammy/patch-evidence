# Prior art

The sources below were opened on 5 December 2026. Nothing here was re-checked since, so versions,
star counts and project status are as they stood on that date.

## Tools

| Tool | What it does | What it means for patch-evidence |
|---|---|---|
| [Vouch](https://github.com/mitchellh/vouch) | Gates pull request authors on a `VOUCHED.td` list (MIT, about 5,200 stars, created February 2026) | Identity layer. patch-evidence only displays Vouch status |
| [Good Egg](https://github.com/2ndSetAI/good-egg) | Scores authors from their merged pull request graph (MIT, 2.0.0 in March 2026) | Identity layer, not evidence about a change |
| [maintainer-radar](https://github.com/jackspiece/maintainer-radar) | Ranks open pull requests from metadata: CI state, conflicts, size (MIT, 5 stars, v0.21.0) | Triage of the queue, not evidence about a change |
| [CodeRabbit Verify](https://www.coderabbit.ai/blog/introducing-coderabbit-verify) | Writes test scenarios for the affected behaviour, runs them in a sandbox and keeps one pull request comment up to date ([docs](https://docs.coderabbit.ai/verify/pull-requests)); hosted and commercial, public beta since 18 November 2026 | Execution evidence is now a vendor product, chosen by a model, app-level and hosted. The open, deterministic, own-runner, unit-level version is still unfilled |
| [agent-acceptance](https://github.com/KlldYKG/agent-acceptance) | Runs a pull request's added tests on base and head and samples mutants on changed files with mutmut 2.5.x; its quick start uses `pull_request_target` (Apache-2.0, 1.0.1 on 19 November 2026, 0 stars) | The closest overlap, covering two checks. It has no changed-line coverage, line-scoped mutation, differential stage or report digest |
| [python-mutation-report](https://github.com/marketplace/actions/python-mutation-report) | Runs mutmut on a pull request's changed lines and comments (MIT, 0 stars, last push March 2025) | Small and stale. Changed-line mutation alone is not a product |
| [diff-cover](https://github.com/Bachmann1234/diff_cover) | Reports coverage of diff lines from coverage XML (Apache-2.0, 12.0.0 on 4 December 2026) | Changed-line coverage is solved, so it is one input here and not the product |
| [mutmut](https://github.com/boxed/mutmut) | Mutation testing for Python (3.10.0, 2 December 2026); documents no git-diff or line-range selection and does not mutate code outside functions | patch-evidence uses a built-in mutator instead |
| [GitHub pull request limits](https://github.blog/changelog/2026-06-17-limit-open-pull-requests-for-users-without-write-access/) | Caps open pull requests for users without write access, with later [exemptions by account age or merged pull requests](https://github.blog/changelog/2026-10-28-pull-request-limits-exempt-contributors-by-age-or-history/) | The platform owns the layer of who may open a pull request. None of these features runs the pull request's code |
| OSS Maintainer Toolkit | A GitHub repository search found no such project (unverified) | Nothing to compare against |

## Positioning

The layers that judge who opened a pull request, or give a model's opinion of it, are crowded, and a
vendor has moved into execution. No open, deterministic tool found in this survey combines
fail-before and pass-after tests, changed-line coverage, line-scoped mutation and base-versus-head
differential testing in one digestible report under the two-workflow pattern. patch-evidence fills that
gap: every number comes from an executed check, no model writes a verdict, and it never uses
`pull_request_target`. The mutation engine choice is recorded in
[ADR 0001](adr/0001-mutation-engine.md).

## To re-check

If agent-acceptance gains adopters and a `pull_request` design, contributing to it is the better
course. Last checked on 17 December 2026: no stars or forks, no workflow using it in a GitHub code
search, and its quick start still uses `pull_request_target`. The operator looks again before
any outreach.
