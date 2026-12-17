# Configuration

Settings live in `.patch-evidence.yml` at the root of the analysed repository. The file is optional.
It is read from the base revision (the merge base of the base and head), so a pull request cannot
relax the rules that judge it. `--config PATH` replaces it with a file of your choice.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `version` | integer | `1` | Config format; only `1` is accepted. |
| `language` | string | `python` | Only `python` is accepted. |
| `src` | list of paths | `["."]` | Folders, relative to the repository root, that hold source files. |
| `test_command` | string | `python -m pytest` | Command that runs the tests; it must accept pytest arguments. |
| `install_command` | string | none | Command that installs the project and its test tools before the tests. |
| `budget.total_minutes` | number, above 0 up to 600 | `10` | Time limit for the whole run. |
| `budget.mutation.max_mutants` | integer, 0 to 1000 | `50` | Most mutants to run. |
| `budget.differential.max_examples` | integer, 1 to 10000 | `200` | Generated inputs per compared function. |
| `budget.differential.per_call_timeout_s` | number, above 0 up to 60 | `2` | Seconds allowed for one compared call. |
| `stages` | list of stage names | `[diff, tests, coverage, mutation, differential]` | Stages to run. |
| `llm` | any | none | Accepted and ignored in this version. |
| `fail_on.new_test_failures` | boolean | `false` | Fail when a test that passes on base fails on head. |
| `fail_on.pre_pass_tests` | boolean | `false` | Fail when a new or changed test already passes on base. |
| `fail_on.changed_line_coverage_below` | number, 0 to 100 | not set | Fail when changed-line coverage is below this percentage. |
| `fail_on.mutation_score_below` | number, 0 to 100 | not set | Fail when the mutation score is below this percentage. |

The stage names are `diff`, `tests`, `coverage`, `mutation`, `differential` and `properties`.
`properties` reports `skipped` in this version. Later stages use results of earlier ones, so
leaving out `tests` also skips the checks that need a test run.

## Example

```yaml
version: 1
language: python
src: [src]
test_command: python -m pytest tests
install_command: python -m pip install -e . pytest
budget:
  total_minutes: 15
  mutation:
    max_mutants: 80
  differential:
    max_examples: 100
    per_call_timeout_s: 1.5
stages: [diff, tests, coverage, mutation, differential]
fail_on:
  new_test_failures: true
  pre_pass_tests: true
  changed_line_coverage_below: 80
  mutation_score_below: 60
```

## Command line overrides

`--stages`, `--test-command` and `--fail-on` (only `new_test_failures` and `pre_pass_tests`)
override the file. `--timeout` limits each run of the test command in seconds (default 600) and
has no config key.

## Errors

An unknown key, a wrong type or a value out of range ends the run with exit code 2 and one line
naming the key. See the [quick start](quickstart.md) for how to read a report.
