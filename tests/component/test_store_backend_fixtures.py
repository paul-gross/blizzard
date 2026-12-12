"""The store-backend fixtures: a store per case at the revision asked for, dropped with its case."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.hub.store import MIGRATIONS_DIR as HUB_MIGRATIONS_DIR
from blizzard.runner import runtime
from blizzard.runner.store import MIGRATIONS_DIR as RUNNER_MIGRATIONS_DIR
from tests.support.migrations.store_backends import (
    Backend,
    MigratedHub,
    RunnerHost,
    Selection,
    hub_stores,
    runner_hosts,
)
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import migrate_to


def _parent_of_head(migrations_dir: Path) -> str:
    script = ScriptDirectory(str(migrations_dir))
    head = script.get_current_head()
    assert head is not None
    parent = script.get_revision(head).down_revision
    assert isinstance(parent, str)
    return parent


_HUB_PARENT = _parent_of_head(HUB_MIGRATIONS_DIR)
_RUNNER_PARENT = _parent_of_head(RUNNER_MIGRATIONS_DIR)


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


def test_migrated_hub_stands_at_the_requested_revision_as_migrate_to_does(
    migrated_hub: MigratedHub, store_backend: Backend, tmp_path: Path
) -> None:
    runner, engine = migrated_hub(_HUB_PARENT)

    assert runner.current_revision() == _HUB_PARENT
    assert engine.url.get_backend_name() == ("postgresql" if store_backend is Backend.POSTGRES else "sqlite")
    if store_backend is Backend.SQLITE:
        other = tmp_path / "other"
        other.mkdir()
        _, expected = migrate_to(other, _HUB_PARENT)
        assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == schema_snapshot(
            expected, exemptions={}, name_exemptions={}
        )
        expected.dispose()


def test_migrated_hub_builds_one_store_per_case(migrated_hub: MigratedHub) -> None:
    migrated_hub(_HUB_PARENT)

    with pytest.raises(RuntimeError, match="one store per case"):
        migrated_hub(_HUB_PARENT)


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


def test_a_case_that_raises_still_has_its_stores_dropped(
    store_backend: Backend, store_selection: Selection, tmp_path: Path
) -> None:
    server = store_selection.postgres_url
    urls: list[str] = []
    held: list[sa.Connection] = []

    with (
        pytest.raises(_CaseFailed),
        hub_stores(store_backend, tmp_path, server) as hub,
        runner_hosts(store_backend, tmp_path / "host", server) as host,
    ):
        _, engine = hub(_HUB_PARENT)
        urls.append(engine.url.render_as_string(hide_password=False))
        urls.append(host().db_url)
        # A connection the case leaves open does not keep its database alive.
        held.append(create_engine_from_url(urls[-1]).connect())
        raise _CaseFailed

    if store_backend is Backend.POSTGRES:
        assert server is not None
        assert not any(_database_exists(server, url) for url in urls)
    for connection in held:
        connection.close()
        connection.engine.dispose()
