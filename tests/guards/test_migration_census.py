"""The census must account for every parametrized case and backend."""

from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from tests.support.migrations.census import ROOTS, Case, MigrationCensus, gaps, tally

HUB = "src/winter_fleet/hub/store/migrations/tests/20200101_0000_old_test.py::test_case"
RUNNER = "src/winter_fleet/runner/store/migrations/tests/20200101_0000_old_test.py::test_case"


def _case(base: str, variant: str, backend: str | None, category: str | None = None, reason: str | None = None) -> Case:
    return Case(f"{base}[{variant}-{backend}]", (base, variant), backend, category, reason)


def test_unported_case_and_missing_backend_leg_are_reported() -> None:
    cases = [
        _case(HUB, "a", "sqlite"),
        _case(HUB, "b", None),
        _case(RUNNER, "a", "sqlite"),
        _case(RUNNER, "a", "postgres"),
    ]
    problems = gaps(cases, {case.nodeid for case in cases})
    assert len(problems) == 2
    assert cases[0].nodeid in problems[0]
    assert cases[1].nodeid in problems[1]


def test_unpassed_case_and_missing_store_directory_are_reported() -> None:
    case = _case(HUB, "old", "sqlite", "sqlite", "SQLite-specific behavior")
    problems = gaps([case], set())
    assert any("runner/store/migrations/tests" in problem for problem in problems)
    assert f"not passed: {case.nodeid}" in problems


def test_explicit_backend_only_and_no_store_cases_are_distinct() -> None:
    cases = [
        _case(HUB, "neutral", None, "no-store", "checks revision metadata"),
        _case(RUNNER, "sqlite-only", "sqlite", "sqlite", "checks SQLite-specific behavior"),
    ]
    assert gaps(cases, {case.nodeid for case in cases}) == []


def test_exception_needs_a_nonblank_reason() -> None:
    cases = [_case(HUB, "neutral", None, "no-store", "  "), _case(RUNNER, "sqlite", "sqlite", "sqlite")]
    problems = gaps(cases, {case.nodeid for case in cases})
    assert len(problems) == 2
    assert all("exception requires a reason" in problem for problem in problems)


def test_plugin_deselection_and_uncollected_file_are_accounted_for(tmp_path: Path) -> None:
    census = MigrationCensus()
    item = Mock(spec=pytest.Item)
    item.nodeid = HUB
    census.pytest_deselected([item])
    directory = tmp_path / ROOTS[0]
    directory.mkdir(parents=True)
    (directory / "20200101_0000_old_test.py").touch()
    session = Mock(spec=pytest.Session)
    session.items = []
    session.config.rootpath = tmp_path
    census.pytest_collection_finish(session)
    assert f"deselected: {HUB}" in census.collection_problems
    assert any("no cases collected from file" in problem for problem in census.collection_problems)


def test_silent_collection_removal_is_accounted_for() -> None:
    census = MigrationCensus()
    item = Mock(spec=pytest.Item)
    item.nodeid = HUB
    items = [cast(pytest.Item, item)]
    hook = census.pytest_collection_modifyitems(items)
    next(hook)
    items.clear()
    with pytest.raises(StopIteration):
        next(hook)
    assert census.collection_problems == [f"removed from collection: {HUB}"]


def test_tally_counts_passed_cases_per_store_and_backend() -> None:
    cases = [
        _case(HUB, "a", "sqlite"),
        _case(HUB, "a", "postgres"),
        _case(HUB, "b", "postgres"),
        _case(RUNNER, "a", "sqlite"),
        _case(RUNNER, "a", "postgres"),
        _case(RUNNER, "neutral", None, "no-store", "checks revision metadata"),
    ]
    passed = {case.nodeid for case in cases} - {cases[4].nodeid}
    assert tally(cases, passed) == [
        "tally: hub on sqlite: 1 passed",
        "tally: hub on postgres: 2 passed",
        "tally: runner on sqlite: 1 passed",
        "tally: runner on postgres: 0 passed",
    ]
