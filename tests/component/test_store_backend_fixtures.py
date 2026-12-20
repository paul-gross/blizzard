"""The store-backend fixtures: a store per case at the revision asked for, dropped with its case."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from tests.support.migrations.store_backends import (
    BACKEND_ENV,
    STORE_MARKER,
    Backend,
    MigratedHub,
    RunnerHost,
    Selection,
    hub_stores,
    runner_hosts,
)
from tests.support.migrations.tail import revision_before_head
from tests.support.repo_files import repo_root
from tests.support.scaffolding import hub_migration_prototype
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.migrations import MigrationRunner
from winter_fleet.hub.store import MIGRATIONS_DIR as HUB_MIGRATIONS_DIR
from winter_fleet.runner import runtime
from winter_fleet.runner.store import MIGRATIONS_DIR as RUNNER_MIGRATIONS_DIR


def _below_head(migrations_dir: Path) -> str:
    # The URL is never opened: finding the revision reads the script tree alone.
    return revision_before_head(MigrationRunner(migrations_dir, "sqlite://"))


_HUB_PARENT = _below_head(HUB_MIGRATIONS_DIR)
_RUNNER_PARENT = _below_head(RUNNER_MIGRATIONS_DIR)


def _table_names(url: str) -> set[str]:
    engine = create_engine_from_url(url)
    try:
        return set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _database_exists(server_url: str, store_url: str) -> bool:
    engine = create_engine_from_url(
        sa.make_url(server_url).set(drivername="postgresql+psycopg").render_as_string(False)
    )
    try:
        with engine.connect() as connection:
            found = connection.execute(
                sa.text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": sa.make_url(store_url).database}
            )
            return found.first() is not None
    finally:
        engine.dispose()


@pytest.mark.parametrize("revision", ["head", _HUB_PARENT])
def test_migrated_hub_stands_at_the_requested_revision(
    migrated_hub: MigratedHub, store_backend: Backend, revision: str
) -> None:
    runner, engine = migrated_hub(revision)

    assert runner.current_revision() == (runner.script_head() if revision == "head" else revision)
    assert engine.url.get_backend_name() == ("postgresql" if store_backend is Backend.POSTGRES else "sqlite")


def test_migrated_hub_at_head_on_sqlite_copies_the_prototype_as_migrate_to_does(
    migrated_hub: MigratedHub, store_backend: Backend, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    item = cast(pytest.Item, request.node)  # pyright: ignore[reportUnknownMemberType]
    assert item.get_closest_marker(STORE_MARKER)

    migrated_hub("head")

    if store_backend is Backend.SQLITE:
        assert (tmp_path / "hub.db").read_bytes() == hub_migration_prototype().read_bytes()


def test_migrated_hub_builds_one_store_per_case(migrated_hub: MigratedHub) -> None:
    migrated_hub(_HUB_PARENT)

    with pytest.raises(RuntimeError, match="one store per case"):
        migrated_hub(_HUB_PARENT)


def test_hub_foreign_keys_reject_a_missing_tenant(migrated_hub: MigratedHub) -> None:
    _, engine = migrated_hub("head")
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys = ON")
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO runner_registrations (runner_id, name, added_at, tenant_id)"
                " VALUES ('rn_invalid', 'invalid', '2026-01-01', 'tenant_missing')"
            )
        )


@pytest.mark.parametrize("revision", ["head", _RUNNER_PARENT])
def test_runner_host_stands_at_the_requested_revision(
    runner_host: RunnerHost, store_backend: Backend, revision: str
) -> None:
    config = runner_host(revision)

    migrations = runtime.migration_runner(config)
    assert migrations.current_revision() == (migrations.script_head() if revision == "head" else revision)
    assert sa.make_url(config.db_url).get_backend_name() == (
        "postgresql" if store_backend is Backend.POSTGRES else "sqlite"
    )


def test_runner_host_builds_one_store_per_case(runner_host: RunnerHost) -> None:
    runner_host()

    with pytest.raises(RuntimeError, match="one store per case"):
        runner_host()


def test_two_hub_cases_hold_their_own_stores_and_stamps(
    store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    url = store_selection.postgres_url
    for name in ("a", "b"):
        (tmp_path / name).mkdir()

    with (
        hub_stores(store_backend, tmp_path / "a", url) as build_a,
        hub_stores(store_backend, tmp_path / "b", url) as build_b,
    ):
        runner_a, engine_a = build_a(_HUB_PARENT)
        runner_b, engine_b = build_b(_HUB_PARENT)
        with engine_a.begin() as connection:
            connection.execute(sa.text("CREATE TABLE only_in_a (id integer)"))
        runner_a.upgrade("head")

        assert engine_a.url != engine_b.url
        assert runner_a.current_revision() == runner_a.script_head()
        assert runner_b.current_revision() == _HUB_PARENT
        assert "only_in_a" not in sa.inspect(engine_b).get_table_names()


def test_two_runner_cases_hold_their_own_stores_and_stamps(
    store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    url = store_selection.postgres_url

    with (
        runner_hosts(store_backend, tmp_path / "a", url) as build_a,
        runner_hosts(store_backend, tmp_path / "b", url) as build_b,
    ):
        config_a = build_a(_RUNNER_PARENT)
        config_b = build_b()
        engine = create_engine_from_url(config_a.db_url)
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE only_in_a (id integer)"))
        engine.dispose()

        assert config_a.db_url != config_b.db_url
        assert runtime.migration_runner(config_a).current_revision() == _RUNNER_PARENT
        migrations_b = runtime.migration_runner(config_b)
        assert migrations_b.current_revision() == migrations_b.script_head()
        assert "only_in_a" not in _table_names(config_b.db_url)


class _CaseFailed(Exception):
    pass


def test_a_case_that_raises_still_releases_its_stores(
    store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    server = store_selection.postgres_url
    engines: list[tuple[sa.Engine, object]] = []
    urls: list[str] = []
    held: list[sa.Connection] = []

    with (
        pytest.raises(_CaseFailed),
        hub_stores(store_backend, tmp_path, server) as hub,
        runner_hosts(store_backend, tmp_path / "host", server) as host,
    ):
        _, engine = hub(_HUB_PARENT)
        engines.append((engine, engine.pool))
        urls.append(engine.url.render_as_string(hide_password=False))
        urls.append(host().db_url)
        # A connection the case leaves open does not keep its database alive.
        held.append(create_engine_from_url(urls[-1]).connect())
        raise _CaseFailed

    # Disposing an engine replaces its pool.
    assert all(engine.pool is not pool for engine, pool in engines)
    if store_backend is Backend.POSTGRES:
        assert server is not None
        assert not any(_database_exists(server, url) for url in urls)
    for connection in held:
        connection.close()
        connection.engine.dispose()


def test_the_session_refuses_an_unknown_backend_before_collecting() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-p", "no:cacheprovider", str(Path(__file__))],
        cwd=repo_root(),
        env={**os.environ, BACKEND_ENV: "mysql"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert BACKEND_ENV in result.stderr
