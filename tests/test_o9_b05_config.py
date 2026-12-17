"""Bead B05, the `.patch-evidence.yml` loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from patch_evidence.config import (
    DEFAULT_STAGES,
    DEFAULT_TEST_COMMAND,
    MAX_CONFIG_BYTES,
    STAGES,
    Budget,
    Config,
    ConfigError,
    FailOn,
    load,
    parse,
    with_overrides,
)

SPEC_EXAMPLE = """\
version: 1
language: python
src: ["src/"]
test_command: "pytest -q"
install_command: "pip install -e .[test]"
budget:
  total_minutes: 10
  mutation:
    max_mutants: 50
  differential:
    max_examples: 200
    per_call_timeout_s: 2
stages: [diff, tests, coverage, mutation, differential]   # add 'properties' for the LLM stage
llm:
  provider: anthropic
  model: "<model-id>"
  max_units: 5
fail_on:
  new_test_failures: true
  pre_pass_tests: false
  changed_line_coverage_below: null
  mutation_score_below: null
"""


@pytest.mark.parametrize("text", ["", "\n\n", "# only a comment\n", "---\n", "{}\n"])
def test_o9_b05_empty_text_gives_the_defaults(text: str) -> None:
    config = parse(text)

    assert config == Config()
    assert config.version == 1
    assert config.language == "python"
    assert config.src == (".",)
    assert config.test_command == DEFAULT_TEST_COMMAND == "python -m pytest"
    assert config.install_command is None
    assert config.stages == DEFAULT_STAGES
    assert config.budget == Budget(10.0, 50, 200, 2.0)
    assert config.fail_on == FailOn(False, False, None, None)


def test_o9_b05_the_spec_example_is_read_key_by_key() -> None:
    config = parse(SPEC_EXAMPLE)

    assert config.version == 1
    assert config.language == "python"
    assert config.src == ("src",)
    assert config.test_command == "pytest -q"
    assert config.install_command == "pip install -e .[test]"
    assert config.budget == Budget(
        total_minutes=10.0, max_mutants=50, max_examples=200, per_call_timeout_s=2.0
    )
    assert config.stages == ("diff", "tests", "coverage", "mutation", "differential")
    assert config.fail_on == FailOn(new_test_failures=True)
    assert config.test_timeout_s == 600.0


def test_o9_b05_nested_budget_keys_land_in_the_flat_budget() -> None:
    config = parse(
        "budget:\n"
        "  total_minutes: 2.5\n"
        "  mutation: {max_mutants: 0}\n"
        "  differential: {max_examples: 10000, per_call_timeout_s: 60}\n"
    )

    assert config.budget == Budget(2.5, 0, 10000, 60.0)
    only_one = parse("budget: {mutation: {max_mutants: 5}}").budget
    assert only_one == Budget(max_mutants=5)


def test_o9_b05_whole_numbers_are_stored_as_floats_where_the_field_is_a_float() -> None:
    config = parse(
        "budget: {total_minutes: 600, differential: {per_call_timeout_s: 1}}\n"
        "fail_on: {changed_line_coverage_below: 0, mutation_score_below: 100}\n"
    )

    assert isinstance(config.budget.total_minutes, float) and config.budget.total_minutes == 600.0
    assert isinstance(config.budget.per_call_timeout_s, float)
    assert isinstance(config.fail_on.changed_line_coverage_below, float)
    assert config.fail_on.changed_line_coverage_below == 0.0
    assert isinstance(config.fail_on.mutation_score_below, float)
    assert config.fail_on.mutation_score_below == 100.0
    assert parse("fail_on: {mutation_score_below: 62.5}").fail_on.mutation_score_below == 62.5


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("stages: [properties, tests, diff]", ("diff", "tests", "properties")),
        ("stages: [differential]", ("differential",)),
        ("stages: []", ()),
        ("stages: [" + ", ".join(reversed(STAGES)) + "]", STAGES),
    ],
)
def test_o9_b05_stages_come_out_in_pipeline_order(text: str, expected: tuple[str, ...]) -> None:
    assert parse(text).stages == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("src: [src/]", ("src",)),
        ("src: ['./lib', 'pkg/sub/']", ("lib", "pkg/sub")),
        ("src: ['.']", (".",)),
        ("src: [src, 'src/', lib]", ("src", "lib")),
    ],
)
def test_o9_b05_src_paths_are_normalised(text: str, expected: tuple[str, ...]) -> None:
    assert parse(text).src == expected


@pytest.mark.parametrize("text", ["fail_on:\n", "fail_on: null\n", "fail_on: {}\n"])
def test_o9_b05_an_empty_fail_on_turns_every_rule_off(text: str) -> None:
    assert parse(text).fail_on == FailOn()
    strict = parse(
        "fail_on:\n"
        "  new_test_failures: yes\n"
        "  pre_pass_tests: true\n"
        "  changed_line_coverage_below: 80\n"
    ).fail_on
    assert strict == FailOn(True, True, 80.0, None)


def test_o9_b05_a_null_value_counts_as_a_missing_key() -> None:
    text = (
        "version: null\nlanguage: ~\nsrc:\ntest_command: null\ninstall_command: null\n"
        "budget: {total_minutes: null, mutation: null, differential: {max_examples: null}}\n"
        "stages: null\nllm: null\nfail_on: {new_test_failures: null}\n"
    )

    assert parse(text) == Config()


def test_o9_b05_llm_is_read_and_ignored() -> None:
    config = parse(
        "llm:\n  provider: other\n  anything: [1, {deep: true}]\n  test_timeout_s: 1\n"
        "test_command: pytest\n"
    )

    assert config == Config(test_command="pytest")
    assert parse("llm: none") == Config()


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ("colour: blue", "colour"),
        ("test_timeout_s: 30", "test_timeout_s"),
        ("budget: {minutes: 5}", "budget.minutes"),
        ("budget: {mutation: {max: 5}}", "budget.mutation.max"),
        ("budget: {differential: {examples: 5}}", "budget.differential.examples"),
        ("fail_on: {typo: true}", "fail_on.typo"),
        ("7: seven", "7"),
        ("version: 2", "version"),
        ("version: '1'", "version"),
        ("version: true", "version"),
        ("language: javascript", "language"),
        ("language: [python]", "language"),
        ("src: src", "src"),
        ("src: []", "src"),
        ("src: [/etc]", "src"),
        ("src: [../other]", "src"),
        ("src: [a/../../b]", "src"),
        ("src: ['']", "src"),
        ("src: [3]", "src"),
        ("src: ['a\\\\b']", "src"),
        ("test_command: ''", "test_command"),
        ("test_command: '   '", "test_command"),
        ("test_command: [pytest, -q]", "test_command"),
        ("install_command: ''", "install_command"),
        ("install_command: 5", "install_command"),
        ("budget: 10", "budget"),
        ("budget: {total_minutes: 0}", "budget.total_minutes"),
        ("budget: {total_minutes: -1}", "budget.total_minutes"),
        ("budget: {total_minutes: 601}", "budget.total_minutes"),
        ("budget: {total_minutes: '10'}", "budget.total_minutes"),
        ("budget: {total_minutes: true}", "budget.total_minutes"),
        ("budget: {total_minutes: .nan}", "budget.total_minutes"),
        ("budget: {total_minutes: .inf}", "budget.total_minutes"),
        ("budget: {mutation: 5}", "budget.mutation"),
        ("budget: {mutation: {max_mutants: -1}}", "budget.mutation.max_mutants"),
        ("budget: {mutation: {max_mutants: 1001}}", "budget.mutation.max_mutants"),
        ("budget: {mutation: {max_mutants: 5.0}}", "budget.mutation.max_mutants"),
        ("budget: {mutation: {max_mutants: true}}", "budget.mutation.max_mutants"),
        ("budget: {differential: {max_examples: 0}}", "budget.differential.max_examples"),
        ("budget: {differential: {max_examples: 10001}}", "budget.differential.max_examples"),
        (
            "budget: {differential: {per_call_timeout_s: 0}}",
            "budget.differential.per_call_timeout_s",
        ),
        (
            "budget: {differential: {per_call_timeout_s: 61}}",
            "budget.differential.per_call_timeout_s",
        ),
        ("stages: diff", "stages"),
        ("stages: [diff, lint]", "stages"),
        ("stages: [diff, tests, diff]", "stages"),
        ("stages: [1]", "stages"),
        ("fail_on: [new_test_failures]", "fail_on"),
        ("fail_on: {new_test_failures: 1}", "fail_on.new_test_failures"),
        ("fail_on: {pre_pass_tests: 'true'}", "fail_on.pre_pass_tests"),
        ("fail_on: {changed_line_coverage_below: true}", "fail_on.changed_line_coverage_below"),
        ("fail_on: {changed_line_coverage_below: 100.5}", "fail_on.changed_line_coverage_below"),
        ("fail_on: {mutation_score_below: -1}", "fail_on.mutation_score_below"),
        ("fail_on: {mutation_score_below: '60'}", "fail_on.mutation_score_below"),
    ],
)
def test_o9_b05_a_bad_key_or_value_is_an_error_naming_its_path(text: str, path: str) -> None:
    with pytest.raises(ConfigError) as caught:
        parse(text)

    assert path in str(caught.value)


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("src: [unclosed", "YAML"),
        ("a: b: c", "YAML"),
        ("\tversion: 1", "YAML"),
        ("version: 1\n---\nversion: 1\n", "YAML"),
        ("llm: " + "[" * 1000 + "]" * 1000, "YAML"),  # nested deeper than the parser can go
        ("- diff\n- tests\n", "mapping"),
        ("just a sentence", "mapping"),
        ("42", "mapping"),
    ],
)
def test_o9_b05_text_that_is_not_a_yaml_mapping_is_an_error(text: str, word: str) -> None:
    with pytest.raises(ConfigError) as caught:
        parse(text)

    assert word in str(caught.value)


def test_o9_b05_text_over_the_size_limit_is_refused_and_the_limit_itself_is_allowed() -> None:
    head = "test_command: pytest\n"
    at_limit = head + "#" * (MAX_CONFIG_BYTES - len(head))
    assert len(at_limit.encode("utf-8")) == MAX_CONFIG_BYTES

    assert parse(at_limit).test_command == "pytest"
    with pytest.raises(ConfigError) as caught:
        parse(at_limit + "#")
    assert "too large" in str(caught.value)
    # The limit counts bytes, not characters.
    wide = head + "#" + "é" * (MAX_CONFIG_BYTES // 2)
    assert len(wide) < MAX_CONFIG_BYTES < len(wide.encode("utf-8"))
    with pytest.raises(ConfigError):
        parse(wide)


def test_o9_b05_an_error_message_is_one_short_line() -> None:
    hostile = "k" * 5000 + "\\nsecond line"

    with pytest.raises(ConfigError) as caught:
        parse(f'"{hostile}": 1\n')

    message = str(caught.value)
    assert 0 < len(message) <= 300
    assert "\n" not in message and "\r" not in message
    with pytest.raises(ConfigError) as caught:
        parse("language: " + "x" * 5000)
    assert len(str(caught.value)) <= 300 and "language" in str(caught.value)


def test_o9_b05_load_reads_a_file_and_none_means_defaults(tmp_path: Path) -> None:
    path = tmp_path / "profile.yml"
    path.write_text(SPEC_EXAMPLE, encoding="utf-8")

    assert load(None) == Config()
    assert load(path) == parse(SPEC_EXAMPLE)
    assert load(path).fail_on.new_test_failures is True
    empty = tmp_path / "empty.yml"
    empty.write_bytes(b"")
    assert load(empty) == Config()


def test_o9_b05_load_turns_every_file_problem_into_a_config_error(tmp_path: Path) -> None:
    missing = tmp_path / "nowhere.yml"
    with pytest.raises(ConfigError) as caught:
        load(missing)
    assert "nowhere.yml" in str(caught.value)

    with pytest.raises(ConfigError):
        load(tmp_path)  # a folder

    not_utf8 = tmp_path / "latin.yml"
    not_utf8.write_bytes(b"test_command: caf\xe9\n")
    with pytest.raises(ConfigError):
        load(not_utf8)

    huge = tmp_path / "huge.yml"
    huge.write_bytes(b"test_command: pytest\n" + b"#" * MAX_CONFIG_BYTES)
    with pytest.raises(ConfigError) as caught:
        load(huge)
    assert "too large" in str(caught.value)

    bad = tmp_path / "bad.yml"
    bad.write_text("fail_on: {typo: true}\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load(bad)
    assert "fail_on.typo" in str(caught.value)


def test_o9_b05_overrides_give_a_new_config_and_leave_the_old_one_alone() -> None:
    before = parse(
        "stages: [diff, tests]\n"
        "fail_on: {pre_pass_tests: true, changed_line_coverage_below: 80, mutation_score_below: 50}\n"
    )

    after = with_overrides(
        before,
        fail_on=["new_test_failures"],
        stages=["mutation", "diff"],
        test_command="pytest -x",
        test_timeout_s=30,
    )

    assert after.fail_on == FailOn(True, True, 80.0, 50.0)
    assert after.stages == ("diff", "mutation")
    assert after.test_command == "pytest -x"
    assert after.test_timeout_s == 30.0 and isinstance(after.test_timeout_s, float)
    assert before.fail_on == FailOn(False, True, 80.0, 50.0)
    assert before.stages == ("diff", "tests")
    assert before.test_command == DEFAULT_TEST_COMMAND
    assert before.test_timeout_s == 600.0
    assert with_overrides(before) == before
    both = with_overrides(Config(), fail_on={"pre_pass_tests", "new_test_failures"})
    assert both.fail_on == FailOn(True, True, None, None)
    assert with_overrides(Config(), stages=[]).stages == ()
    assert with_overrides(before, stages=None, test_command=None).stages == ("diff", "tests")


@pytest.mark.parametrize(
    ("fail_on", "stages", "test_command", "test_timeout_s", "path"),
    [
        (["bogus"], None, None, None, "fail_on.bogus"),
        (["changed_line_coverage_below"], None, None, None, "fail_on.changed_line_coverage_below"),
        (["mutation_score_below"], None, None, None, "fail_on.mutation_score_below"),
        (["pre_pass_tests", "PRE_PASS_TESTS"], None, None, None, "fail_on.PRE_PASS_TESTS"),
        ([], ["diff", "lint"], None, None, "stages"),
        ([], ["tests", "tests"], None, None, "stages"),
        ([], None, "", None, "test_command"),
        ([], None, "  ", None, "test_command"),
        ([], None, None, 0, "test_timeout_s"),
        ([], None, None, -5.0, "test_timeout_s"),
        ([], None, None, float("inf"), "test_timeout_s"),
        ([], None, None, float("nan"), "test_timeout_s"),
    ],
)
def test_o9_b05_a_bad_override_is_a_config_error(
    fail_on: list[str],
    stages: list[str] | None,
    test_command: str | None,
    test_timeout_s: float | None,
    path: str,
) -> None:
    with pytest.raises(ConfigError) as caught:
        with_overrides(
            Config(),
            fail_on=fail_on,
            stages=stages,
            test_command=test_command,
            test_timeout_s=test_timeout_s,
        )

    assert path in str(caught.value)
