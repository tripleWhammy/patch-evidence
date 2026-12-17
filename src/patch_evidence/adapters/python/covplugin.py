"""A pytest plugin (`-p patch_evidence.adapters.python.covplugin`) that records coverage per test.

It runs inside the sandbox, in the process that runs the tests, and does nothing unless
``PATCH_EVIDENCE_COVERAGE_FILE`` names a data file.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Generator
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from coverage import Coverage

_DATA_FILE_ENV = "PATCH_EVIDENCE_COVERAGE_FILE"  # `coverage.DATA_FILE_ENV`
_PLUGIN_NAME = "patch-evidence-coverage-recorder"


class _Recorder:
    def __init__(self, cov: Coverage) -> None:
        self._cov = cov

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, None, None]:
        """Setup, call and teardown of one test run under its node id."""
        self._cov.switch_context(item.nodeid)
        try:
            yield
        finally:
            self._cov.switch_context("")

    def pytest_unconfigure(self) -> None:
        self._cov.stop()
        self._cov.save()


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    """Start measuring before pytest imports the initial conftest.py files.

    A plugin named with ``-p`` is registered before this hook is called, and pytest's own
    implementation, which imports the conftests, runs last. Starting any later (at configure)
    would miss the import-time lines of every module a conftest imports.
    """
    data_file = os.environ.get(_DATA_FILE_ENV)
    if not data_file:
        return
    import coverage

    cov = coverage.Coverage(data_file=data_file, config_file=False, branch=False)
    # The sys.monitoring core (the default from Python 3.14) cannot tell tests apart. Versions
    # of coverage.py without this option do not default to that core.
    with contextlib.suppress(coverage.CoverageException):
        cov.set_option("run:core", "ctrace")
    cov.set_option("run:disable_warnings", ["no-data-collected", "module-not-measured"])
    cov.start()
    early_config.pluginmanager.register(_Recorder(cov), _PLUGIN_NAME)
