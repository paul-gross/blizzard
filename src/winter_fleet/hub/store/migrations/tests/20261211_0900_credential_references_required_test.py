"""The credential-references-required revision: a store whose every repository and work source names a credential of
its tenant crosses over keyed on its credentials, the secret column gone; a record naming none, an unknown one, or
another tenant's is refused before any write, named; a re-run changes nothing; and the downgrade refills the secret
from each record's credential, an App credential's included."""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from sqlalchemy import event

from tests.support.migrations.project_columns_migration import insert, query, run_step
from tests.support.migrations.store_backends import Backend, MigratedHub, Selection, hub_stores, postgres_database
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component

_PARENT = "20261210_0900_usage_effort"
_REVISION = "20261211_0900_credential_references_required"
_MODULE = importlib.import_module(f"winter_fleet.hub.store.migrations.versions.{_REVISION}")
_TENANT = "ten_a"
_OTHER = "ten_b"
_FORGE = "frg_gh"
_TOKEN = ("cred_token", "gh-token", "github.token")
_APP = ("cred_app", "app-key", "github.app-installation")


def _seed_credentials(engine: sa.Engine) -> None:
    insert(engine, "tenants", [{"tenant_id": t, "name": t.removeprefix("ten_")} for t in (_TENANT, _OTHER)])
    insert(
        engine,
        "forges",
        [
            dict[str, object](forge_id=f, tenant_id=t, slug="github", name="GitHub", kind="github")
            for f, t in ((_FORGE, _TENANT), ("frg_other", _OTHER))
        ],
    )
    insert(
        engine,
        "secrets",
        [
            dict[str, object](name=n, tenant_id=t)
            for n, t in ((_TOKEN[1], _TENANT), (_APP[1], _TENANT), ("theirs", _OTHER))
        ],
    )
    credentials: list[dict[str, object]] = [
        {
            "credential_id": c,
            "tenant_id": _TENANT,
            "slug": c,
            "name": c,
            "forge_id": _FORGE,
            "binding": b,
            "secret_name": n,
            "settings": "{}",
            "authority": c,
        }
        for c, n, b in (_TOKEN, _APP)
    ]
    credentials.append(
        {
            "credential_id": "cred_theirs",
            "tenant_id": _OTHER,
            "slug": "theirs",
            "name": "theirs",
            "forge_id": "frg_other",
            "binding": "github.token",
            "secret_name": "theirs",
            "settings": "{}",
            "authority": "theirs",
        }
    )
    insert(engine, "credentials", credentials)


def _repository(slug: str, credential: str | None, secret: str = _TOKEN[1]) -> dict[str, object]:
    return {
        "repository_id": f"repo_{slug}",
        "slug": slug,
        "forge_id": _FORGE,
        "owner": "acme",
        "repo": slug,
        "secret_name": secret,
        "credential_id": credential,
        "tenant_id": _TENANT,
    }


def _source(slug: str, credential: str | None, secret: str | None = _TOKEN[1]) -> dict[str, object]:
    return {
        "work_source_id": f"wsrc_{slug}",
        "slug": slug,
        "provider": "github",
        "locator": f"acme/{slug}",
        "forge_id": _FORGE,
        "annotate": False,
        "secret_name": secret,
        "credential_id": credential,
        "tenant_id": _TENANT,
    }


def _seed_linked_store(engine: sa.Engine) -> None:
    _seed_credentials(engine)
    insert(engine, "repositories", [_repository("core", _TOKEN[0]), _repository("legacy", _APP[0], _APP[1])])
    insert(
        engine, "repository_lifecycle_facts", [{"repository_id": "repo_legacy", "retired": True, "tenant_id": _TENANT}]
    )
    insert(engine, "work_sources", [_source("issues", _TOKEN[0]), _source("app-issues", _APP[0], _APP[1])])
    insert(
        engine,
        "work_source_lifecycle_facts",
        [{"work_source_id": "wsrc_app-issues", "retired": True, "tenant_id": _TENANT}],
    )


def _columns(engine: sa.Engine, table: str) -> dict[str, bool]:
    return {str(c["name"]): bool(c["nullable"]) for c in sa.inspect(engine).get_columns(table)}


def _foreign_keys(engine: sa.Engine, table: str) -> dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]]:
    return {
        str(f["name"]): (str(f["referred_table"]), tuple(f["constrained_columns"]), tuple(f["referred_columns"]))
        for f in sa.inspect(engine).get_foreign_keys(table)
    }


def _version(engine: sa.Engine) -> str:
    return str(query(engine, "SELECT version_num FROM alembic_version")[0][0])


def _snapshot(engine: sa.Engine) -> dict[str, object]:
    return schema_snapshot(engine, exemptions={}, name_exemptions={})


def _state(engine: sa.Engine) -> tuple[dict[str, object], dict[str, list[tuple[object, ...]]]]:
    """Read the schema and all affected rows through a newly connected engine."""
    fresh = create_engine_from_url(engine.url.render_as_string(hide_password=False))
    try:
        tables = {
            "tenants": "tenant_id",
            "forges": "forge_id",
            "secrets": "tenant_id, name",
            "credentials": "credential_id",
            "repositories": "repository_id",
            "repository_lifecycle_facts": "repository_id",
            "work_sources": "work_source_id",
            "work_source_lifecycle_facts": "work_source_id",
            "alembic_version": "version_num",
        }
        return _snapshot(fresh), {
            table: query(fresh, f"SELECT * FROM {table} ORDER BY {key}") for table, key in tables.items()
        }
    finally:
        fresh.dispose()


def test_a_store_whose_records_name_credentials_crosses_over_keyed_on_them(
    migrated_hub: MigratedHub, store_selection: Selection, tmp_path: Path
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed_linked_store(engine)

    runner.upgrade(_REVISION)

    assert query(engine, "SELECT slug, credential_id FROM repositories ORDER BY slug") == [
        ("core", _TOKEN[0]),
        ("legacy", _APP[0]),
    ]
    assert query(engine, "SELECT slug, credential_id FROM work_sources ORDER BY slug") == [
        ("app-issues", _APP[0]),
        ("issues", _TOKEN[0]),
    ]
    for table, key in (
        ("repositories", "fk_repositories_credentials"),
        ("work_sources", "fk_work_sources_credentials"),
    ):
        columns, keys = _columns(engine, table), _foreign_keys(engine, table)
        assert "secret_name" not in columns and columns["credential_id"] is False
        assert keys[key] == ("credentials", ("tenant_id", "credential_id"), ("tenant_id", "credential_id"))
        assert not any(referred == "secrets" for referred, _, _ in keys.values())
    # The crossed-over store is held to the declared schema at head.
    runner.upgrade("head")
    from contextlib import nullcontext

    if engine.dialect.name == "postgresql":
        assert store_selection.postgres_url is not None
        database = postgres_database(store_selection.postgres_url, prefix="declared_hub")
    else:
        database = nullcontext(f"sqlite:///{tmp_path / 'declared.db'}")
    with database as url:
        declared = create_engine_from_url(url)
        try:
            s.metadata.create_all(declared)
            tables = ("repositories", "work_sources")
            migrated, schema = _snapshot(engine), _snapshot(declared)
            assert {t: migrated[t] for t in tables} == {t: schema[t] for t in tables}
        finally:
            declared.dispose()


@pytest.mark.parametrize(
    ("table", "row", "reason"),
    [
        pytest.param(
            "repositories",
            _repository("stray", None),
            "repository stray names no credential (blizzard hub repo edit stray --credential)",
            id="repo-null",
        ),
        pytest.param(
            "work_sources",
            _source("stray", None),
            "work source stray names no credential (blizzard hub source edit stray --credential)",
            id="source-null",
        ),
        pytest.param(
            "repositories",
            _repository("stray", "cred_gone"),
            "repository stray names credential cred_gone, which does not exist",
            id="repo-unknown",
        ),
        pytest.param(
            "work_sources",
            _source("stray", "cred_gone"),
            "work source stray names credential cred_gone, which does not exist",
            id="source-unknown",
        ),
        pytest.param(
            "repositories",
            _repository("stray", "cred_theirs"),
            "repository stray names credential cred_theirs of tenant ten_b",
            id="repo-other-tenant",
        ),
        pytest.param(
            "work_sources",
            _source("stray", "cred_theirs"),
            "work source stray names credential cred_theirs of tenant ten_b",
            id="source-other-tenant",
        ),
    ],
)
def test_a_record_naming_no_credential_of_its_tenant_is_refused_before_any_write(
    migrated_hub: MigratedHub, table: str, row: dict[str, object], reason: str
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed_linked_store(engine)
    insert(engine, table, [row])
    before = _state(engine)

    with pytest.raises(RuntimeError) as refused:
        runner.upgrade(_REVISION)

    assert f"tenant a ({_TENANT}): {reason}" in str(refused.value)
    assert _version(engine) == _PARENT
    assert _state(engine) == before


def test_a_retired_record_naming_no_credential_is_refused_too(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed_linked_store(engine)
    insert(engine, "repositories", [_repository("gone", None)])
    insert(
        engine, "repository_lifecycle_facts", [{"repository_id": "repo_gone", "retired": True, "tenant_id": _TENANT}]
    )
    before = _state(engine)

    with pytest.raises(RuntimeError, match="repository gone names no credential"):
        runner.upgrade(_REVISION)

    assert _version(engine) == _PARENT
    assert _state(engine) == before


def test_interrupted_upgrade_rolls_back_or_resumes_to_a_clean_upgrade(
    migrated_hub: MigratedHub,
    store_backend: Backend,
    store_selection: Selection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed_linked_store(engine)
    parent = _state(engine)

    batch_alter = Operations.batch_alter_table

    @contextmanager
    def interrupt(self: Operations, table_name: str, *args: Any, **kwargs: Any):
        with batch_alter(self, table_name, *args, **kwargs) as batch:
            yield batch
        if table_name == "repositories":
            raise RuntimeError("interrupted after repository contraction")

    with monkeypatch.context() as patch:
        patch.setattr(Operations, "batch_alter_table", interrupt)
        with pytest.raises(RuntimeError, match="interrupted after repository contraction"):
            runner.upgrade(_REVISION)

    fresh = create_engine_from_url(engine.url.render_as_string(hide_password=False))
    try:
        assert _version(fresh) == _PARENT
        if store_backend == Backend.POSTGRES:
            assert _state(fresh) == parent
        else:
            assert "secret_name" in _columns(fresh, "repositories")
            assert "secret_name" in _columns(fresh, "work_sources")
            assert sa.inspect(fresh).has_table("_alembic_tmp_repositories")
            assert "secret_name" not in _columns(fresh, "_alembic_tmp_repositories")
            assert query(fresh, "SELECT * FROM _alembic_tmp_repositories") == []
            schema, rows = _state(fresh)
            del schema["_alembic_tmp_repositories"]
            assert (schema, rows) == parent
    finally:
        fresh.dispose()

    runner.upgrade(_REVISION)
    (tmp_path / "reference").mkdir()
    with hub_stores(store_backend, tmp_path / "reference", store_selection.postgres_url) as reference:
        clean_runner, clean_engine = reference(_PARENT)
        _seed_linked_store(clean_engine)
        clean_runner.upgrade(_REVISION)
        schema, rows = _state(engine)
        clean_schema, clean_rows = _state(clean_engine)
        # The historical tenant migration mints each store's default tenant ID independently.
        rows["tenants"] = [row for row in rows["tenants"] if row[0] in (_TENANT, _OTHER)]
        clean_rows["tenants"] = [row for row in clean_rows["tenants"] if row[0] in (_TENANT, _OTHER)]
        assert (schema, rows) == (clean_schema, clean_rows)


def test_downgrade_fills_all_rows_in_bounded_pages(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed_credentials(engine)
    count = _MODULE._BATCH_ROWS + 1
    insert(engine, "repositories", [_repository(f"repo{i}", _TOKEN[0]) for i in range(count)])
    insert(engine, "work_sources", [_source(f"source{i}", _APP[0], _APP[1]) for i in range(count)])
    runner.upgrade(_REVISION)
    updates: list[str] = []
    batch_sizes: dict[str, list[int]] = {"repositories": [], "work_sources": []}

    def record(
        conn: object, cursor: Any, statement: str, parameters: object, context: object, executemany: bool
    ) -> None:
        lowered = statement.lower()
        for table in batch_sizes:
            if lowered.startswith(f"update {table} "):
                updates.append(lowered)
                batch_sizes[table].append(cursor.rowcount)

    event.listen(sa.engine.Engine, "after_cursor_execute", record)
    try:
        runner.downgrade(_PARENT)
    finally:
        event.remove(sa.engine.Engine, "after_cursor_execute", record)
    assert sum(sql.startswith("update repositories ") for sql in updates) == 2
    assert sum(sql.startswith("update work_sources ") for sql in updates) == 2
    for sizes in batch_sizes.values():
        assert all(size <= _MODULE._BATCH_ROWS for size in sizes)
        assert sum(sizes) == count
        assert sizes == [_MODULE._BATCH_ROWS, 1]
    assert query(engine, "SELECT secret_name FROM repositories ORDER BY repository_id") == [(_TOKEN[1],)] * count
    assert query(engine, "SELECT secret_name FROM work_sources ORDER BY work_source_id") == [(_APP[1],)] * count


def test_a_rerun_after_a_stopped_run_finishes_and_then_changes_nothing(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    _seed_linked_store(engine)
    with engine.begin() as conn:
        # A run stopped once the repositories were contracted and before the work sources were.
        for step in _MODULE.UPGRADE_STEPS[:2]:
            run_step(conn, step)
    assert "secret_name" not in _columns(engine, "repositories")
    assert "secret_name" in _columns(engine, "work_sources")

    runner.upgrade(_REVISION)
    crossed = _snapshot(engine)
    with engine.begin() as conn:
        for step in _MODULE.UPGRADE_STEPS:
            run_step(conn, step)

    assert "secret_name" not in _columns(engine, "work_sources")
    assert _snapshot(engine) == crossed


def test_the_downgrade_refills_each_secret_from_its_credential(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    parent = _snapshot(engine)
    _seed_linked_store(engine)
    runner.upgrade(_REVISION)

    runner.downgrade(_PARENT)

    assert _snapshot(engine) == parent
    assert query(engine, "SELECT slug, credential_id, secret_name FROM repositories ORDER BY slug") == [
        ("core", _TOKEN[0], _TOKEN[1]),
        ("legacy", _APP[0], _APP[1]),
    ]
    assert query(engine, "SELECT slug, credential_id, secret_name FROM work_sources ORDER BY slug") == [
        ("app-issues", _APP[0], _APP[1]),
        ("issues", _TOKEN[0], _TOKEN[1]),
    ]
    assert _columns(engine, "repositories")["secret_name"] is False
    assert _columns(engine, "work_sources")["secret_name"] is True
