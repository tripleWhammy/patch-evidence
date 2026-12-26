# ADR 0001: Mutation engine

## Status

Accepted.

## Context

The mutation check must mutate only the lines a pull request changed. [mutmut](https://github.com/boxed/mutmut)
3.10.0 documents function-name patterns, per-function test selection and
`mutate_only_covered_lines`, but no line-range or diff selection, and it does not mutate code
outside functions.

## Decision

Use a built-in mutator written with `libcst`, not `mutmut`. It mutates only nodes whose span lies
inside a changed hunk, with six operator families:

- arithmetic;
- comparison;
- boolean;
- constant;
- return value;
- statement deletion.

An operator is named `family:before→after`, for example `cmp:<→<=`.

The alternative turned down is `mutmut` at function scope, filtering survivors to changed lines
afterwards.

## Consequences

- The mutator is code this project has to maintain.
- Mutants are ordered by file, line, column and operator, and capped by `max_mutants` (default 50).
  Over the cap, a seeded sample is taken, so one seed picks the same mutants.
- Each mutant runs only the tests whose coverage context covers its line. A mutant with no covering
  test counts as survived without a run.
- A mutant is killed only when a test that passed on the unchanged head fails, or can no longer be
  collected. A test that already failed there decides nothing.
- The per-mutant timeout is three times the covering tests' base time, at least 10 seconds. A
  `timeout` counts as neither killed nor survived.
- The score is `killed / (killed + survived)` as a percentage, and `null` when that sum is 0.
