"""Reconcile the collected migration cases with both backend legs and their outcomes."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Generator
from dataclasses import asdict, dataclass
from typing import Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from tests.support.migrations.store_backends import Backend

ROOTS = tuple(f"src/winter_fleet/{store}/store/migrations/tests/" for store in ("hub", "runner"))


@dataclass(frozen=True)
class Case:
    nodeid: str
    key: tuple[object, ...]
    backend: str | None
    category: str | None
    reason: str | None = None


def gaps(cases: list[Case], passed: set[str], observed: dict[str, set[str]] | None = None) -> list[str]:
    """Return every missing case, backend leg, or successful outcome."""
    problems: list[str] = []
    grouped: dict[tuple[object, ...], list[Case]] = defaultdict(list)
    for nodeid, count in Counter(case.nodeid for case in cases).items():
        if count > 1:
            problems.append(f"duplicate node ID: {nodeid}")
    for root in ROOTS:
        if not any(case.nodeid.startswith(root) for case in cases):
            problems.append(f"no cases collected from {root}")
    for case in cases:
        grouped[case.key].append(case)
        if case.nodeid not in passed:
            problems.append(f"not passed: {case.nodeid}")
        if observed is not None:
            actual = observed.get(case.nodeid, set())
            expected_observed: set[str | None] = set() if case.category == "no-store" else {case.backend}
            if actual != expected_observed:
                problems.append(
                    f"backend evidence mismatch: {case.nodeid} (expected {expected_observed}, observed {actual})"
                )
    for group in grouped.values():
        first = group[0]
        categories = {case.category for case in group}
        legs = [case.backend for case in group]
        if any(
            case.category is not None and (not isinstance(case.reason, str) or not case.reason.strip())
            for case in group
        ):
            problems.append(f"exception requires a reason: {first.nodeid}")
            continue
        if len({case.reason for case in group}) != 1:
            problems.append(f"inconsistent exception reason: {first.nodeid}")
            continue
        if categories == {"no-store"} and legs == [None]:
            continue
        if len(categories) == 1 and first.category in ("sqlite", "postgres"):
            expected = {first.category}
        elif categories == {None}:
            expected = {Backend.SQLITE.value, Backend.POSTGRES.value}
        else:
            problems.append(f"invalid classification: {first.nodeid}")
            continue
        if set(legs) != expected or len(legs) != len(expected):
            problems.append(f"missing or duplicate backend leg {sorted(expected)}: {first.nodeid} (found {legs})")
    return problems


def tally(cases: list[Case], passed: set[str]) -> list[str]:
    """The passed cases per store and backend, one line for each pairing."""
    return [
        f"tally: {root.split('/')[2]} on {backend.value}: "
        f"{sum(c.nodeid.startswith(root) and c.backend == backend.value and c.nodeid in passed for c in cases)} passed"
        for root in ROOTS
        for backend in Backend
    ]


class MigrationCensus:
    def __init__(self) -> None:
        self.cases: list[Case] = []
        self.passed: set[str] = set()
        self.deselected: list[str] = []
        self.collection_problems: list[str] = []
        self.worker_inventories: dict[str, tuple[list[Case], list[str]]] = {}
        self.observed: dict[str, set[str]] = defaultdict(set)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None]:
        if not item.nodeid.startswith(ROOTS):
            yield
            return

        def observe(connection: sa.Connection) -> None:
            if not connection.get_execution_options().get("migration_census_admin"):
                dialect = connection.engine.dialect.name
                self.observed[item.nodeid].add("postgres" if dialect == "postgresql" else dialect)

        event.listen(sa.engine.Engine, "engine_connect", observe)
        try:
            yield
        finally:
            event.remove(sa.engine.Engine, "engine_connect", observe)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item) -> Generator[None, Any, None]:
        outcome = yield
        report = outcome.get_result()
        if item.nodeid.startswith(ROOTS):
            report.user_properties.append(("migration_census_backends", sorted(self.observed[item.nodeid])))

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: object) -> None:
        worker = node.gateway.id
        output = getattr(node, "workeroutput", {})
        inventory = output.get("migration_census")
        if error or inventory is None:
            self.collection_problems.append(f"worker {worker} did not finish census: {error}")
            return
        cases = [
            Case(case["nodeid"], tuple(case["key"]), case["backend"], case["category"], case["reason"])
            for case in inventory["cases"]
        ]
        self.worker_inventories[worker] = (cases, inventory["problems"])

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.deselected.extend(item.nodeid for item in items)

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> Generator[None]:
        before = {item.nodeid for item in items}
        yield
        removed = before - {item.nodeid for item in items}
        self.collection_problems.extend(f"removed from collection: {nodeid}" for nodeid in sorted(removed))

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session: pytest.Session) -> None:
        for item in session.items:
            if not item.nodeid.startswith(ROOTS):
                continue
            callspec = getattr(item, "callspec", None)
            params: dict[str, object] = callspec.params if callspec else {}
            ids = tuple(callspec._idlist) if callspec else ()
            if "store_backend" in params:
                # The backend plugin parametrizes first, in its own parametrization call.
                # Direct argument indices are renumbered over the Cartesian product by pytest.
                if next(iter(params)) != "store_backend" or not ids or ids[0] != str(params["store_backend"]):
                    self.collection_problems.append(f"cannot identify backend ID: {item.nodeid}")
                else:
                    ids = ids[1:]
            key = (item.nodeid.split("[", 1)[0], *ids)
            neutral = item.get_closest_marker("migration_no_store")
            only = item.get_closest_marker("migration_backend_only")
            category = (
                "no-store"
                if neutral and not only
                else only.args[0]
                if only and not neutral and len(only.args) == 1
                else "invalid"
                if neutral or only
                else None
            )
            backend = params.get("store_backend")
            marker = neutral or only
            reason = marker.kwargs.get("reason") if marker else None
            self.cases.append(Case(item.nodeid, key, str(backend) if backend is not None else None, category, reason))
        found = {case.nodeid.split("::", 1)[0] for case in self.cases}
        for root in ROOTS:
            directory = session.config.rootpath / root
            files = set(directory.rglob("*_test.py")) | set(directory.rglob("test_*.py"))
            for path in sorted(files):
                relative = path.relative_to(session.config.rootpath).as_posix()
                if relative not in found:
                    self.collection_problems.append(f"no cases collected from file: {relative}")
        self.collection_problems.extend(f"deselected: {nodeid}" for nodeid in self.deselected)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        for name, value in report.user_properties:
            if name == "migration_census_backends" and isinstance(value, list):
                self.observed[report.nodeid].update(
                    backend for backend in cast(list[object], value) if isinstance(backend, str)
                )
        if report.when == "call" and report.passed:
            self.passed.add(report.nodeid)
        elif report.failed or report.skipped:
            self.passed.discard(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        workeroutput = getattr(session.config, "workeroutput", None)
        if workeroutput is not None:
            workeroutput["migration_census"] = {
                "cases": [asdict(case) for case in self.cases],
                "problems": self.collection_problems,
            }
            return
        if self.worker_inventories:
            inventories = list(self.worker_inventories.items())
            _, (self.cases, worker_problems) = inventories[0]
            self.collection_problems.extend(worker_problems)
            for worker, inventory in inventories[1:]:
                if inventory != (self.cases, worker_problems):
                    self.collection_problems.append(f"worker {worker} census inventory differs")
        problems = self.collection_problems + gaps(self.cases, self.passed, self.observed)
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        if terminal:
            terminal.write_sep("=", "migration backend census")
            for case in self.cases:
                category = case.category or ("backend fixture" if case.backend else "unported store case")
                terminal.write_line(f"{category}: {case.nodeid}")
            for line in tally(self.cases, self.passed):
                terminal.write_line(line)
            for problem in problems:
                terminal.write_line(f"ERROR: {problem}")
        if problems and exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
