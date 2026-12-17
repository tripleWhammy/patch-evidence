"""The Python adapter: where each check's stage function lives (resolved by `adapters.base`)."""

from collections.abc import Mapping

NAME = "python"
VERSION = "0.1"
CHECKS: Mapping[str, str] = {
    "diff.units": "patch_evidence.adapters.python.units:stage",
    "tests.delta": "patch_evidence.adapters.python.tests:stage",
    "tests.fail_to_pass": "patch_evidence.adapters.python.fail_to_pass:stage",
    "coverage.changed_lines": "patch_evidence.adapters.python.coverage:stage",
    "mutation.changed_lines": "patch_evidence.adapters.python.mutate_run:stage",
    "differential.behaviour": "patch_evidence.adapters.python.differential:stage",
}
