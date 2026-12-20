"""``ScopeStore`` — the scope repository (component tier).

Exercises ``ensure``/``update``/``record_lifecycle`` — each committing its change row, its
revision compare-and-set, and any lifecycle fact in one transaction — through the read/write
Protocol split (``bzh:repository-split``) on migrated-to-head sqlite. ``ensure``'s
first-write-wins CAS is proven against a pre-seeded row, a losing concurrent second mint."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine
from structlog.testing import capture_logs

from tests.support.scaffolding import default_project, hub_store_connections, migrated_hub_at, seed_project
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.config.changes import ChangeContext, ConfigChange, Door
from winter_fleet.hub.domain.config.errors import ConfigRevisionConflict
from winter_fleet.hub.domain.garden.scopes import Scope, ScopeEdit, ScopeSlug
from winter_fleet.hub.store.errors import HubStoreError
from winter_fleet.hub.store.internal import scope_store
from winter_fleet.hub.store.internal.scope_store import ScopeStore
from winter_fleet.hub.store.schema import config_changes, scope_lifecycle_facts, scopes
from winter_fleet.hub.store.transactions import HubTransactions

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _store_and_engine(tmp_path: Path) -> tuple[ScopeStore, Engine]:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    return ScopeStore(hub_store_connections(engine)), engine


def _store(tmp_path: Path) -> tuple[ScopeStore, str]:
    """A store over a fresh hub, and the id of its one project."""
    store, engine = _store_and_engine(tmp_path)
    return store, default_project(engine)


_CTX = ChangeContext(actor="usr_1", door=Door.CLI)


def _mint(project: str, slug: str, *, description: str = "", at: datetime = _NOW) -> tuple[Scope, ConfigChange]:
    return Scope.new(ScopeSlug.parse(slug), description, _CTX, at=at, project_id=project)


def _ensure(store: ScopeStore, project: str, slug: str, *, description: str = "", at: datetime = _NOW) -> Scope:
    record, change = _mint(project, slug, description=description, at=at)
    return store.ensure(record, change=change)


def _edit(scope: Scope, edit: ScopeEdit) -> tuple[Scope, ConfigChange]:
    result = scope.edit(edit, _CTX, if_match=None, at=_NOW)
    assert result is not None
    return result


def _set_retired(scope: Scope, retired: bool) -> tuple[Scope, ConfigChange]:
    result = scope.set_retired(retired, _CTX, if_match=None, at=_NOW)
    assert result is not None
    return result


def _changes(engine: Engine) -> list[tuple[str, str, int, str]]:
    """The change log past the store's default project, urgency, and settings, whose ``create`` rows the migration wrote."""
    past_the_project = config_changes.c.record_kind.not_in(("project", "urgency", "tenant_settings"))
    with engine.connect() as conn:
        rows = conn.execute(
            hub_store_connections(engine).select(config_changes).where(past_the_project).order_by(config_changes.c.id)
        ).all()
    return [(row.record_kind, row.record_key, row.revision, row.op) for row in rows]


def _facts(engine: Engine) -> list[tuple[str, bool, str]]:
    conns = hub_store_connections(engine)
    of_scope = conns.scope_join(scope_lifecycle_facts, scopes, scope_lifecycle_facts.c.scope_id == scopes.c.scope_id)
    with engine.connect() as conn:
        facts = conns.select(of_scope, scopes.c.slug, scope_lifecycle_facts.c.retired, scope_lifecycle_facts.c.set_by)
        rows = conn.execute(facts.order_by(scope_lifecycle_facts.c.id)).all()
    return [(row.slug, row.retired, row.set_by) for row in rows]


def test_ensure_on_an_unknown_slug_mints_one_row_and_its_create_change(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)

    scope = _ensure(store, project, "blizzard", description="the blizzard repo")

    assert (scope.slug, scope.description, scope.revision) == ("blizzard", "the blizzard repo", 1)
    assert store.get(project, "blizzard") == scope
    assert _changes(engine) == [("scope", "blizzard", 1, "create")]


def test_ensure_on_an_existing_slug_reads_back_the_existing_row_and_writes_nothing(tmp_path: Path) -> None:
    """The CAS's losing branch: a slug already minted, ``ensure`` called again with
    a different description, leaves the stored description untouched."""
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    first = _ensure(store, project, "blizzard", description="original")

    second = _ensure(store, project, "blizzard", description="clobber attempt")

    assert second == first
    stored = store.get(project, "blizzard")
    assert stored is not None
    assert stored.description == "original"
    assert len(_changes(engine)) == 1


def test_ensure_joining_a_unit_commits_with_it_and_reads_back_a_stored_slug_unchanged(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    first = _ensure(store, project, "blizzard", description="original")

    with HubTransactions(hub_store_connections(engine)).begin() as unit:
        fresh, fresh_change = _mint(project, "fresh", description="joined")
        minted = store.ensure(fresh, change=fresh_change, transaction=unit)
        stored, stored_change = _mint(project, "blizzard", description="clobber attempt")
        reread = store.ensure(stored, change=stored_change, transaction=unit)

    assert minted == fresh
    assert reread == first
    assert store.get(project, "fresh") == fresh
    assert _changes(engine) == [("scope", "blizzard", 1, "create"), ("scope", "fresh", 1, "create")]


def test_ensure_losing_a_race_inside_a_unit_rolls_back_only_its_savepoint_and_reads_back_the_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A racing mint commits the slug between the existence check and the insert: the unique index refuses the
    insert, only its savepoint rolls back, and the unit's earlier and later writes still commit."""
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    winner = _ensure(store, project, "blizzard", description="winner")
    checked = scope_store.ensure_scope

    def unchecked(conn: Connection, mint: tuple[Scope, ConfigChange]) -> bool:
        record, _ = mint
        conn.execute(
            scope_store.statements_of(conn)
            .insert(scopes)
            .values(
                scope_id=record.scope_id,
                project_id=record.project_id,
                slug=record.slug,
                description=record.description,
                created_at=record.created_at,
                revision=record.revision,
            )
        )
        return True

    with HubTransactions(hub_store_connections(engine)).begin() as unit:
        before, before_change = _mint(project, "before")
        store.ensure(before, change=before_change, transaction=unit)
        monkeypatch.setattr(scope_store, "ensure_scope", unchecked)
        loser, loser_change = _mint(project, "blizzard", description="loser")
        reread = store.ensure(loser, change=loser_change, transaction=unit)
        monkeypatch.setattr(scope_store, "ensure_scope", checked)
        after, after_change = _mint(project, "after")
        store.ensure(after, change=after_change, transaction=unit)

    assert reread == winner
    assert [slug for _, slug, _, _ in _changes(engine)] == ["blizzard", "before", "after"]
    assert store.get(project, "after") == after


def test_update_writes_the_description_revision_and_change_together(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    scope = _ensure(store, project, "blizzard", description="original")
    edited, change = _edit(scope, ScopeEdit(description="revised"))

    store.update(edited, from_revision=1, change=change)

    stored = store.get(project, "blizzard")
    assert stored is not None
    assert (stored.description, stored.revision) == ("revised", 2)
    assert _changes(engine)[-1] == ("scope", "blizzard", 2, "edit")


def test_update_from_a_moved_revision_conflicts_and_writes_nothing(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    scope = _ensure(store, project, "blizzard", description="original")
    edited, change = _edit(scope, ScopeEdit(description="revised"))
    store.update(edited, from_revision=1, change=change)

    with pytest.raises(ConfigRevisionConflict) as exc_info:
        store.update(edited, from_revision=1, change=change)

    assert exc_info.value.current == 2
    assert len(_changes(engine)) == 2


def test_get_on_an_unknown_slug_is_none(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    assert store.get(project, "ghost") is None


def test_list_all_orders_newest_first_and_marks_retired(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    old = _ensure(store, project, "old")
    _ensure(store, project, "new", at=_NOW.replace(hour=13))
    retired, change = _set_retired(old, True)
    store.record_lifecycle(retired, retired=True, from_revision=1, at=_NOW, by="paul", change=change)

    assert [(s.slug, s.retired) for s in store.list_all()] == [("new", False), ("old", True)]


def test_a_freshly_minted_scope_is_not_retired(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _ensure(store, project, "blizzard")
    assert store.is_retired(project, "blizzard") is False


def test_retire_then_enable_appends_facts_moves_the_revision_and_logs_each(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    scope = _ensure(store, project, "blizzard", description="d")

    retired, change = _set_retired(scope, True)
    store.record_lifecycle(retired, retired=True, from_revision=1, at=_NOW, by="paul", change=change)
    assert store.get(project, "blizzard") == retired
    enabled, change = _set_retired(retired, False)
    store.record_lifecycle(enabled, retired=False, from_revision=2, at=_NOW, by="paul", change=change)

    stored = store.get(project, "blizzard")
    assert stored is not None
    assert (stored.retired, stored.revision, stored.description) == (False, 3, "d")
    assert _facts(engine) == [("blizzard", True, "paul"), ("blizzard", False, "paul")]
    assert [op for *_, op in _changes(engine)] == ["create", "retire", "enable"]


def test_record_lifecycle_from_a_moved_revision_appends_no_fact(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    scope = _ensure(store, project, "blizzard")
    retired, change = _set_retired(scope, True)

    with pytest.raises(ConfigRevisionConflict):
        store.record_lifecycle(retired, retired=True, from_revision=5, at=_NOW, by="paul", change=change)

    assert _facts(engine) == []
    assert len(_changes(engine)) == 1


def test_a_driver_fault_mid_read_raises_the_wrapped_error_and_logs_once(tmp_path: Path) -> None:
    """The schema goes missing out from under an otherwise-healthy engine — a fault
    raised inside the caller's ``with`` block, past connection acquisition, proving the
    seam's wrap site encloses the whole unit of work and not just acquisition."""
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    engine.dispose()
    (tmp_path / "hub.db").unlink()

    with capture_logs() as logs, pytest.raises(HubStoreError) as exc_info:
        store.get(project, "blizzard")

    assert exc_info.value.operation == "get"
    assert exc_info.value.detail
    error_logs = [entry for entry in logs if entry["log_level"] == "error"]
    assert len(error_logs) == 1
    assert error_logs[0]["operation"] == "get"


def test_one_slug_in_two_projects_is_two_scopes(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    other = seed_project(engine, "other")

    mine = _ensure(store, project, "blizzard")
    theirs = _ensure(store, other, "blizzard")

    assert mine.scope_id != theirs.scope_id
    assert (mine.project_id, theirs.project_id) == (project, other)
    assert (store.get(project, "blizzard"), store.get(other, "blizzard")) == (mine, theirs)


def test_every_scope_change_row_names_the_scopes_project(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    scope = _ensure(store, project, "blizzard", description="d")
    edited, change = _edit(scope, ScopeEdit(description="e"))
    store.update(edited, from_revision=1, change=change)
    retired, change = _set_retired(edited, True)
    store.record_lifecycle(retired, retired=True, from_revision=2, at=_NOW, by="paul", change=change)

    with engine.connect() as conn:
        rows = conn.execute(
            hub_store_connections(engine).select(config_changes).where(config_changes.c.record_kind == "scope")
        ).all()
    assert sorted((row.op, row.project_id) for row in rows) == [
        ("create", project),
        ("edit", project),
        ("retire", project),
    ]
