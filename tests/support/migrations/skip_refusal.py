"""Fail a session that skips a backend-selecting case, for a run that must prove every one of them on both backends."""

from __future__ import annotations

import pytest

OPTION = "--refuse-store-backend-skips"


class SkipRefusal:
    """Registered only under :data:`OPTION`; an xfail reports as a skip and is refused with the rest. So is a module
    skipped at collection, whose cases never exist to carry the marker."""

    def __init__(self, marker: str) -> None:
        self.marker = marker
        self.skipped: list[str] = []

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.skipped:
            self.skipped.append(report.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped and self.marker in report.keywords and report.nodeid not in self.skipped:
            self.skipped.append(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if self.skipped and exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        if not self.skipped:
            return
        terminalreporter.write_sep("=", "skipped store backend cases")
        for nodeid in self.skipped:
            terminalreporter.write_line(f"ERROR: skipped: {nodeid}")
