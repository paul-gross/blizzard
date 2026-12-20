"""Isolated hub and runner stores at a requested revision, on the backends a run selects.

SQLite alone by default. PostgreSQL only when :data:`BACKEND_ENV` asks for it, against the disposable server
:data:`POSTGRES_URL_ENV` names, where each store is a database of its own, dropped when its case ends. A requested
backend that is unavailable ends the session with a usage error. ``psycopg`` is never imported at module level."""

from __future__ import annotations

import importlib
import os
import uuid
from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from tests.support.migrations import skip_refusal

if TYPE_CHECKING:
    from winter_fleet.foundation.store.migrations import MigrationRunner
    from winter_fleet.runner.host_config import HostConfig

BACKEND_ENV = "BLIZZARD_TEST_STORE_BACKEND"
POSTGRES_URL_ENV = "BLIZZARD_TEST_POSTGRES_URL"


class Backend(StrEnum):
    SQLITE = "sqlite"
    POSTGRES = "postgres"


_BOTH = "both"

#: The marker every case parametrized over :func:`store_backend` carries, so ``-m`` selects them all wherever they sit.
STORE_MARKER = "store_backends"


@dataclass(frozen=True)
class Selection:
    """The backends a session runs its stores on; ``postgres_url`` is set when PostgreSQL is one of them."""

    backends: tuple[Backend, ...]
    postgres_url: str | None = None


MigratedHub = Callable[[str], "tuple[MigrationRunner, sa.Engine]"]
"""``revision -> (runner, engine)``, as ``migrate_to`` answers."""

RunnerHost = Callable[..., "HostConfig"]
"""``(revision="head") -> HostConfig``, as ``init_host`` answers."""


def driver_available() -> bool:
    try:
        importlib.import_module("psycopg")
    except ImportError:
        return False
    return True


def probe_server(server_url: str) -> None:
    """Create and drop one database on the server, raising where either fails."""
    with postgres_database(server_url, prefix="blizzard_probe"):
        pass


def select_backends(
    environ: Mapping[str, str],
    *,
    driver: Callable[[], bool] = driver_available,
    probe: Callable[[str], None] = probe_server,
) -> Selection:
    """The selection ``environ`` asks for, raising :class:`pytest.UsageError` for one that cannot be had."""
    requested = environ.get(BACKEND_ENV) or Backend.SQLITE.value
    if requested == Backend.SQLITE:
        return Selection((Backend.SQLITE,))
    if requested not in (Backend.POSTGRES, _BOTH):
        raise pytest.UsageError(f"{BACKEND_ENV}={requested!r} is not one of sqlite, postgres, both")
    url = environ.get(POSTGRES_URL_ENV)
    if not url:
        raise pytest.UsageError(
            f"{BACKEND_ENV}={requested} needs {POSTGRES_URL_ENV} to name a disposable PostgreSQL server"
        )
    if not driver():
        raise pytest.UsageError(f"{BACKEND_ENV}={requested} needs psycopg: run with `uv run --extra postgres`")
    try:
        probe(url)
    except Exception as exc:
        reason = str(exc).strip().partition("\n")[0]
        raise pytest.UsageError(
            f"{BACKEND_ENV}={requested}: the server {POSTGRES_URL_ENV} names cannot create and drop a database "
            f"({reason}); start it, and give its role CREATEDB"
        ) from exc
    backends = (Backend.SQLITE, Backend.POSTGRES) if requested == _BOTH else (Backend.POSTGRES,)
    return Selection(backends, url)


@contextmanager
def postgres_database(server_url: str, *, prefix: str) -> Generator[str]:
    """A fresh ``<prefix>_<uuid>`` database on ``server_url``'s server for the span, dropped afterwards along with any
    connection still open on it; yields its URL."""
    server = sa.make_url(server_url)
    if server.drivername == "postgresql":
        server = server.set(drivername="postgresql+psycopg")
    if server.get_backend_name() != "postgresql":
        raise ValueError(f"not a PostgreSQL URL: {server.drivername}")
    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    admin = sa.create_engine(server, isolation_level="AUTOCOMMIT").execution_options(migration_census_admin=True)
    try:
        with admin.connect() as connection:
            connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            yield server.set(database=name).render_as_string(hide_password=False)
        finally:
            with admin.connect() as connection:
                connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


def _once(factory: str) -> Callable[[], None]:
    """A guard refusing a second store from one factory, which SQLite would otherwise answer with the first."""
    built: list[None] = []

    def claim() -> None:
        if built:
            raise RuntimeError(f"{factory} builds one store per case")
        built.append(None)

    return claim


@contextmanager
def hub_stores(backend: Backend, root: Path, postgres_url: str | None) -> Generator[MigratedHub]:
    """One case's hub store factory: ``root`` holds a SQLite store; a PostgreSQL store is dropped on exit."""
    claim = _once("migrated_hub")
    with ExitStack() as cleanup:

        def build(revision: str) -> tuple[MigrationRunner, sa.Engine]:
            from tests.support.scaffolding import MIGRATION_CLOCK, migrate_to
            from winter_fleet.foundation.store.engine import create_engine_from_url
            from winter_fleet.hub.config import HubConfig
            from winter_fleet.hub.runtime import Migrations

            claim()
            if backend is Backend.SQLITE:
                runner, engine = migrate_to(root, revision)
            else:
                assert postgres_url is not None
                url = cleanup.enter_context(postgres_database(postgres_url, prefix="fixture_hub"))
                runner = Migrations(HubConfig(root=root, db_url=url), MIGRATION_CLOCK).runner
                runner.upgrade(revision)
                engine = create_engine_from_url(url)
            cleanup.callback(engine.dispose)
            return runner, engine

        yield build


@contextmanager
def runner_hosts(backend: Backend, root: Path, postgres_url: str | None) -> Generator[RunnerHost]:
    """One case's runner host factory: the host directory is ``root``; a PostgreSQL store is dropped on exit."""
    claim = _once("runner_host")
    with ExitStack() as cleanup:

        def build(revision: str = "head") -> HostConfig:
            from tests.support.config_inputs import init_host
            from winter_fleet.runner import runtime

            claim()
            if backend is Backend.SQLITE:
                config = init_host(root)
            else:
                assert postgres_url is not None
                url = cleanup.enter_context(postgres_database(postgres_url, prefix="fixture_runner"))
                config = init_host(root, db_url=url)
            if revision != "head":
                runtime.migration_runner(config).downgrade(revision)
            return config

        yield build


_SELECTION = pytest.StashKey[Selection]()


def pytest_configure(config: pytest.Config) -> None:
    # An xdist worker inherits the environment its controller has already probed.
    worker = hasattr(config, "workerinput")
    if config.getoption("--migration-census"):
        from tests.support.migrations.census import ROOTS

        if (
            config.option.keyword
            or config.option.markexpr
            or config.option.collectonly
            or config.getoption("ignore", default=[])
            or config.getoption("ignore_glob", default=[])
            or config.getoption("deselect", default=[])
        ):
            raise pytest.UsageError(
                "migration census requires an unfiltered execution, not selection or collection only"
            )
        paths = [(config.invocation_params.dir / arg).resolve() for arg in config.args]
        if len(paths) != len(ROOTS) or set(paths) != {(config.rootpath / root).resolve() for root in ROOTS}:
            raise pytest.UsageError("migration census requires both complete shipped migration test directories")
    config.stash[_SELECTION] = select_backends(os.environ, probe=(lambda _: None) if worker else probe_server)
    if config.getoption(skip_refusal.OPTION):
        if config.stash[_SELECTION].backends != (Backend.SQLITE, Backend.POSTGRES):
            raise pytest.UsageError(f"{skip_refusal.OPTION} requires both store backends")
        # The controller sees every worker's reports.
        if not worker:
            config.pluginmanager.register(skip_refusal.SkipRefusal(STORE_MARKER), "store-backend-skip-refusal")
    if config.getoption("--migration-census"):
        from tests.support.migrations.census import MigrationCensus

        if config.stash[_SELECTION].backends != (Backend.SQLITE, Backend.POSTGRES):
            raise pytest.UsageError("migration census requires both store backends")
        if os.environ.get("BLIZZARD_RUN_RETIRED_MIGRATION_TESTS") != "1":
            raise pytest.UsageError("migration census requires BLIZZARD_RUN_RETIRED_MIGRATION_TESTS=1")
        config.pluginmanager.register(MigrationCensus(), "migration-census")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--migration-census", action="store_true", help="reconcile all shipped migration cases")
    parser.addoption(skip_refusal.OPTION, action="store_true", help="fail on any skipped store_backends case")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "store_backend" in getattr(item, "fixturenames", ()):
            item.add_marker(STORE_MARKER)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "store_backend" in metafunc.fixturenames:
        backends = metafunc.config.stash[_SELECTION].backends
        only = metafunc.definition.get_closest_marker("migration_backend_only")
        if only:
            if len(only.args) != 1 or only.args[0] not in (Backend.SQLITE, Backend.POSTGRES):
                raise pytest.UsageError("migration_backend_only requires one backend: sqlite or postgres")
            backends = tuple(backend for backend in backends if backend == only.args[0])
        metafunc.parametrize("store_backend", backends, ids=[b.value for b in backends], indirect=True)


@pytest.fixture
def store_selection(request: pytest.FixtureRequest) -> Selection:
    return request.config.stash[_SELECTION]


@pytest.fixture
def store_backend(request: pytest.FixtureRequest) -> Backend:
    """The backend this run of the case is on; parametrized over the session's selection."""
    return request.param


@pytest.fixture
def migrated_hub(store_backend: Backend, store_selection: Selection, tmp_path: Path) -> Generator[MigratedHub]:
    with hub_stores(store_backend, tmp_path, store_selection.postgres_url) as build:
        yield build


@pytest.fixture
def runner_host(store_backend: Backend, store_selection: Selection, tmp_path: Path) -> Generator[RunnerHost]:
    with runner_hosts(store_backend, tmp_path, store_selection.postgres_url) as build:
        yield build
