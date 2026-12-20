"""``RoutineStore`` — the routine repository (component tier).

Each write commits the row, its revision compare-and-set, any lifecycle fact or
``routine_scopes`` link or unlink, and its change row in one transaction; a minted default scope joins the
routine write's unit through ``ScopeStore.ensure``.
Migrated-to-head sqlite-on-disk — the ``tests/component/hub/store/internal/test_work_item_store.py`` shape."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict, Unpack

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError

from tests.support.scaffolding import (
    count_queries,
    default_project,
    hub_scoped,
    hub_store_connections,
    migrated_hub_at,
    stamp,
)
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, ConfigChange, Door, RecordKind
from winter_fleet.hub.domain.config.errors import ConfigRevisionConflict
from winter_fleet.hub.domain.garden.routines import Routine, RoutineSlugTakenError
from winter_fleet.hub.domain.garden.scopes import Scope, ScopeMint, ScopeSlug
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.hub.store.internal.routine_scope_store import RoutineScopeStore
from winter_fleet.hub.store.internal.routine_store import RoutineStore, set_linked_scopes
from winter_fleet.hub.store.internal.scope_store import ScopeStore
from winter_fleet.hub.store.transactions import HubTransactions

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _store_and_engine(tmp_path: Path) -> tuple[RoutineStore, Engine]:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        conn.execute(s.scopes.insert().values(stamp(s.scopes, slug="blizzard", description="", created_at=_NOW)))
    return RoutineStore(hub_store_connections(engine)), engine


def _store(tmp_path: Path) -> tuple[RoutineStore, str]:
    """A store over a fresh hub holding the scope ``blizzard``, and the id of its one project."""
    store, engine = _store_and_engine(tmp_path)
    return store, default_project(engine)


class _RoutineFields(TypedDict, total=False):
    routine_id: str
    slug: str
    name: str
    graph_name: str
    default_scope_slug: str
    created_at: datetime
    default_model: list[str]
    default_effort: str | None
    default_harnesses: list[str]


def _routine(project: str, **overrides: Unpack[_RoutineFields]) -> Routine:
    fields: _RoutineFields = {
        "routine_id": "rtn_1",
        "slug": "nightly",
        "name": "nightly",
        "graph_name": "alpha",
        "default_scope_slug": "blizzard",
        "created_at": _NOW,
        "default_model": ["blizzard:advanced"],
        "default_effort": "high",
    }
    fields.update(overrides)
    return Routine(project_id=project, **fields)


_CTX = ChangeContext(actor="usr_1", door=Door.CLI)


def _change(routine: Routine, op: ChangeOp = ChangeOp.CREATE) -> ConfigChange:
    return ConfigChange.of(_CTX, RecordKind.ROUTINE, routine.name, routine.revision, op, (), _NOW)


def _create(store: RoutineStore, routine: Routine) -> Routine:
    return store.create(routine, change=_change(routine))


@contextmanager
def _minting(engine: Engine, mint: ScopeMint) -> Generator[Transaction]:
    """A unit holding ``mint``'s scope ensure, which the routine write then joins."""
    connections = hub_store_connections(engine)
    with HubTransactions(connections).begin() as unit:
        record, change = mint
        ScopeStore(connections).ensure(record, change=change, transaction=unit)
        yield unit


def _changes(engine: Engine) -> list[tuple[str, str, int, str]]:
    """The change log past the store's default project, urgency, and settings, whose ``create`` rows the migration wrote."""
    changes = s.config_changes
    with engine.connect() as conn:
        rows = conn.execute(
            hub_scoped(
                select(changes)
                .where(changes.c.record_kind.not_in(("project", "urgency", "tenant_settings")))
                .order_by(changes.c.id)
            )
        ).all()
    return [(row.record_kind, row.record_key, row.revision, row.op) for row in rows]


def _retire(store: RoutineStore, routine: Routine, retired: bool = True) -> Routine:
    transition = routine.set_retired(retired, _CTX, if_match=None, at=_NOW)
    assert transition is not None
    moved, change = transition
    return store.record_lifecycle(
        moved, retired=retired, from_revision=routine.revision, at=_NOW, by="paul", change=change
    )


def test_create_then_get_round_trips(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    routine = _routine(project)

    _create(store, routine)

    assert store.get("rtn_1") == routine


def test_create_links_the_default_and_commits_its_change(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)

    _create(store, _routine(project))

    assert RoutineScopeStore(hub_store_connections(engine)).list_scopes("rtn_1") == ["blizzard"]
    assert _changes(engine) == [("routine", "nightly", 1, "create")]


def test_create_with_a_scope_mint_commits_the_scope_and_both_changes(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    mint = Scope.new(ScopeSlug.parse("fresh"), "", _CTX, at=_NOW, project_id=project)

    routine = _routine(project, default_scope_slug="fresh")
    with _minting(engine, mint) as unit:
        store.create(routine, change=_change(routine), transaction=unit)

    assert ScopeStore(hub_store_connections(engine)).get(project, "fresh") is not None
    assert _changes(engine) == [("scope", "fresh", 1, "create"), ("routine", "nightly", 1, "create")]


def test_a_refused_create_leaves_its_scope_mint_unwritten(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    _create(store, _routine(project))
    mint = Scope.new(ScopeSlug.parse("fresh"), "", _CTX, at=_NOW, project_id=project)

    with pytest.raises(RoutineSlugTakenError):
        refused = _routine(project, routine_id="rtn_2", default_scope_slug="fresh")
        with _minting(engine, mint) as unit:
            store.create(refused, change=_change(refused), transaction=unit)

    assert ScopeStore(hub_store_connections(engine)).get(project, "fresh") is None
    assert len(_changes(engine)) == 1


def test_create_with_an_empty_model_preference_reads_back_empty(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _create(store, _routine(project, default_model=[]))

    stored = store.get("rtn_1")
    assert stored is not None
    assert stored.default_model == []


def test_create_with_a_harnesses_preference_reads_back(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _create(store, _routine(project, default_harnesses=["claude_code", "codex"]))

    stored = store.get("rtn_1")
    assert stored is not None
    assert stored.default_harnesses == ["claude_code", "codex"]


def test_create_with_no_harnesses_preference_reads_back_empty(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _create(store, _routine(project, default_harnesses=[]))

    stored = store.get("rtn_1")
    assert stored is not None
    assert stored.default_harnesses == []


def test_get_by_slug(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _create(store, _routine(project))

    assert store.get_by_slug(project, "nightly") == store.get("rtn_1")
    assert store.get_by_slug(project, "ghost") is None


def test_get_unknown_id_is_none(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    assert store.get("rtn_ghost") is None


def test_list_all_orders_newest_first(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _create(store, _routine(project, routine_id="rtn_old", slug="old", name="old", created_at=_NOW))
    _create(store, _routine(project, routine_id="rtn_new", slug="new", name="new", created_at=_NOW.replace(hour=13)))

    ids = [r.routine_id for r in store.list_all()]

    assert ids == ["rtn_new", "rtn_old"]


def test_update_changes_everything_but_name_and_id_and_moves_the_revision(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    routine = _create(store, _routine(project))
    edited = replace(
        routine,
        graph_name="beta",
        default_model=["basic"],
        default_effort="low",
        default_harnesses=["claude_code"],
        revision=2,
    )

    store.update(edited, from_revision=1, change=_change(edited, ChangeOp.EDIT))

    assert store.get("rtn_1") == edited
    assert _changes(engine)[-1] == ("routine", "nightly", 2, "edit")


def test_update_to_a_minted_default_links_it_and_commits_its_create(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    routine = _create(store, _routine(project))
    edited = replace(routine, default_scope_slug="fresh", revision=2)
    mint = Scope.new(ScopeSlug.parse("fresh"), "", _CTX, at=_NOW, project_id=project)

    with _minting(engine, mint) as unit:
        store.update(edited, from_revision=1, change=_change(edited, ChangeOp.EDIT), transaction=unit)

    assert RoutineScopeStore(hub_store_connections(engine)).list_scopes("rtn_1") == ["blizzard", "fresh"]
    assert _changes(engine)[1:] == [("scope", "fresh", 1, "create"), ("routine", "nightly", 2, "edit")]


def test_update_from_a_moved_revision_conflicts_and_writes_nothing(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    routine = _create(store, _routine(project))
    edited = replace(routine, graph_name="beta", default_scope_slug="fresh", revision=2)
    mint = Scope.new(ScopeSlug.parse("fresh"), "", _CTX, at=_NOW, project_id=project)

    with pytest.raises(ConfigRevisionConflict) as exc_info, _minting(engine, mint) as unit:
        store.update(edited, from_revision=4, change=_change(edited, ChangeOp.EDIT), transaction=unit)

    assert exc_info.value.current == 1
    assert store.get("rtn_1") == routine
    assert ScopeStore(hub_store_connections(engine)).get(project, "fresh") is None
    assert len(_changes(engine)) == 1


# --- Lifecycle (retire/enable brake) — the ScopeStore shape ----------


def test_a_freshly_minted_routine_is_not_retired(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _create(store, _routine(project))
    assert store.is_retired("rtn_1") is False


def test_retire_then_enable_moves_the_revision_and_logs_each(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    routine = _create(store, _routine(project))

    retired = _retire(store, routine)
    assert store.get("rtn_1") == retired
    assert store.is_retired("rtn_1") is True

    enabled = _retire(store, retired, retired=False)
    assert store.get("rtn_1") == enabled
    assert (enabled.retired, enabled.revision) == (False, 3)
    assert [op for *_, op in _changes(engine)] == ["create", "retire", "enable"]


def test_record_lifecycle_from_a_moved_revision_appends_no_fact(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    routine = _create(store, _routine(project))
    transition = routine.set_retired(True, _CTX, if_match=None, at=_NOW)
    assert transition is not None
    moved, change = transition

    with pytest.raises(ConfigRevisionConflict):
        store.record_lifecycle(moved, retired=True, from_revision=9, at=_NOW, by="paul", change=change)

    assert store.is_retired("rtn_1") is False
    assert len(_changes(engine)) == 1


def test_retired_ids_and_list_all_reflect_only_the_newest_fact_per_routine(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    a = _create(store, _routine(project, routine_id="rtn_a", slug="a", name="a"))
    b = _create(store, _routine(project, routine_id="rtn_b", slug="b", name="b"))

    _retire(store, a)
    _retire(store, _retire(store, b), retired=False)

    assert store.retired_ids() == {"rtn_a"}
    assert {r.routine_id: r.retired for r in store.list_all()} == {"rtn_a": True, "rtn_b": False}


# --- Routine scope links: RoutineStore writes them, RoutineScopeStore reads them ----


@dataclass(frozen=True)
class _Links:
    """The routine adapter's link writes beside the join's reads, over one hub."""

    routines: RoutineStore
    reads: RoutineScopeStore

    def list_scopes(self, routine_id: str) -> list[str]:
        return self.reads.list_scopes(routine_id)

    def links_for(self, routine_ids: list[str]) -> dict[str, dict[str, datetime | None]]:
        return self.reads.links_for(routine_ids)

    def list_routines(self, scope_id: str) -> list[str]:
        return self.reads.list_routines(scope_id)

    def link(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        return self.routines.link(routine, scope_slug, from_revision=from_revision, change=change)

    def unlink(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        return self.routines.unlink(routine, scope_slug, from_revision=from_revision, change=change)


def _routine_scope_store(tmp_path: Path) -> tuple[_Links, Routine, Engine]:
    routine_store, engine = _store_and_engine(tmp_path)
    routine = _create(routine_store, _routine(default_project(engine)))
    with engine.begin() as conn:
        conn.execute(s.scopes.insert().values(stamp(s.scopes, slug="other", description="", created_at=_NOW)))
    return _Links(routine_store, RoutineScopeStore(hub_store_connections(engine))), routine, engine


def _scope_id(engine: Engine, slug: str) -> str:
    scope = ScopeStore(hub_store_connections(engine)).get(default_project(engine), slug)
    assert scope is not None
    return scope.scope_id


def _relink(store: _Links, routine: Routine, slug: str, *, link: bool) -> Routine:
    linked = store.list_scopes(routine.routine_id)
    scopes = [*linked, slug] if link else [x for x in linked if x != slug]
    transition = routine.with_scopes(linked, scopes, _CTX, if_match=None, at=_NOW)
    assert transition is not None
    moved, change = transition
    verb = store.link if link else store.unlink
    return verb(moved, slug, from_revision=routine.revision, change=change)


def test_link_then_list_scopes_round_trips_moving_the_revision(tmp_path: Path) -> None:
    store, routine, engine = _routine_scope_store(tmp_path)

    linked = _relink(store, routine, "other", link=True)

    assert store.list_scopes("rtn_1") == ["blizzard", "other"]
    reread = RoutineStore(hub_store_connections(engine)).get("rtn_1")
    assert reread is not None
    assert reread.revision == linked.revision == 2
    assert _changes(engine)[-1] == ("routine", "nightly", 2, "edit")


def _linked_at(engine: Engine) -> dict[str, datetime | None]:
    links = s.routine_scopes.join(s.scopes, s.routine_scopes.c.scope_id == s.scopes.c.scope_id)
    with engine.connect() as conn:
        rows = conn.execute(hub_scoped(select(s.scopes.c.slug, s.routine_scopes.c.linked_at).select_from(links))).all()
    return {row.slug: row.linked_at for row in rows}


def test_each_link_is_stamped_when_written_and_a_relink_keeps_the_first_stamp(tmp_path: Path) -> None:
    store, routine, engine = _routine_scope_store(tmp_path)
    later = _NOW + timedelta(hours=1)
    transition = routine.with_scopes(["blizzard"], ["blizzard", "other"], _CTX, if_match=None, at=later)
    assert transition is not None
    moved, change = transition

    store.link(moved, "other", from_revision=routine.revision, change=change)
    edited = replace(moved, graph_name="beta", revision=moved.revision + 1)
    edit = ConfigChange.of(
        _CTX, RecordKind.ROUTINE, edited.name, edited.revision, ChangeOp.EDIT, (), later + timedelta(hours=1)
    )
    RoutineStore(hub_store_connections(engine)).update(edited, from_revision=moved.revision, change=edit)

    assert _linked_at(engine) == {"blizzard": _NOW, "other": later}


def test_unlink_removes_the_link(tmp_path: Path) -> None:
    store, routine, engine = _routine_scope_store(tmp_path)
    linked = _relink(store, routine, "other", link=True)

    _relink(store, linked, "other", link=False)

    assert store.list_scopes("rtn_1") == ["blizzard"]
    assert len(_changes(engine)) == 3


@pytest.mark.parametrize("size", [2, 20])
def test_set_linked_scopes_has_bounded_statement_count(tmp_path: Path, size: int) -> None:
    store, engine = _store_and_engine(tmp_path)
    routine = _create(store, _routine(default_project(engine)))
    old = [f"old-{i}" for i in range(size)]
    new = [f"new-{i}" for i in range(size)]
    with engine.begin() as conn:
        for slug in old + new:
            conn.execute(s.scopes.insert().values(stamp(s.scopes, slug=slug, description="", created_at=_NOW)))
    connections = hub_store_connections(engine)
    with connections.write("seed") as conn:
        set_linked_scopes(
            conn,
            replace(routine, revision=2),
            ["blizzard", *old],
            from_revision=1,
            change=_change(replace(routine, revision=2), ChangeOp.EDIT),
        )
    moved = replace(routine, revision=3)

    def write() -> None:
        with connections.write("replace") as conn:
            set_linked_scopes(conn, moved, ["blizzard", *new], from_revision=2, change=_change(moved, ChangeOp.EDIT))

    assert count_queries(engine, write) == 8
    assert set(RoutineScopeStore(connections).list_scopes(routine.routine_id)) == {"blizzard", *new}
    assert _changes(engine)[-1] == ("routine", "nightly", 3, "edit")


def test_set_linked_scopes_missing_scope_rolls_back_revision_and_links(tmp_path: Path) -> None:
    store, routine, engine = _routine_scope_store(tmp_path)
    moved = replace(routine, revision=2)
    with (
        pytest.raises(IntegrityError),
        hub_store_connections(engine).write("replace", expect=(IntegrityError,)) as conn,
    ):
        set_linked_scopes(conn, moved, ["missing"], from_revision=1, change=_change(moved, ChangeOp.EDIT))

    assert store.list_scopes(routine.routine_id) == ["blizzard"]
    assert store.routines.get(routine.routine_id) == routine
    assert len(_changes(engine)) == 1


def test_set_linked_scopes_batches_and_preserves_retained_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import winter_fleet.foundation.store.batching as batching

    monkeypatch.setattr(batching, "BATCH_SIZE", 2)
    store, engine = _store_and_engine(tmp_path)
    routine = _create(store, _routine(default_project(engine)))
    old = [f"old-{i}" for i in range(5)]
    new = [f"new-{i}" for i in range(5)]
    with engine.begin() as conn:
        for slug in old + new:
            conn.execute(s.scopes.insert().values(stamp(s.scopes, slug=slug, description="", created_at=_NOW)))
    connections = hub_store_connections(engine)
    second = replace(routine, revision=2)
    with connections.write("seed") as conn:
        set_linked_scopes(conn, second, ["blizzard", *old], from_revision=1, change=_change(second, ChangeOp.EDIT))
    third = replace(routine, revision=3)
    later = _NOW + timedelta(hours=1)
    change = ConfigChange.of(_CTX, RecordKind.ROUTINE, third.name, 3, ChangeOp.EDIT, (), later)

    def write() -> None:
        with connections.write("replace") as conn:
            set_linked_scopes(conn, third, ["blizzard", *new], from_revision=2, change=change)

    assert count_queries(engine, write) == 14

    assert _linked_at(engine) == {"blizzard": _NOW, **dict.fromkeys(new, later)}
    assert store.get("rtn_1") == third
    assert _changes(engine)[-1] == ("routine", "nightly", 3, "edit")


def test_link_from_a_moved_revision_conflicts_and_links_nothing(tmp_path: Path) -> None:
    store, routine, engine = _routine_scope_store(tmp_path)
    transition = routine.with_scopes(["blizzard"], ["blizzard", "other"], _CTX, if_match=None, at=_NOW)
    assert transition is not None
    moved, change = transition

    with pytest.raises(ConfigRevisionConflict):
        store.link(moved, "other", from_revision=3, change=change)

    assert store.list_scopes("rtn_1") == ["blizzard"]
    assert len(_changes(engine)) == 1


def test_list_scopes_for_an_unlinked_routine_is_empty(tmp_path: Path) -> None:
    store, _, _ = _routine_scope_store(tmp_path)

    assert store.list_scopes("rtn_ghost") == []


def test_links_for_reads_every_link_beside_its_stamp_and_keeps_an_unlinked_id(tmp_path: Path) -> None:
    store, routine, engine = _routine_scope_store(tmp_path)
    _relink(store, routine, "other", link=True)
    with engine.begin() as conn:
        conn.execute(
            hub_scoped(
                s.routine_scopes.update()
                .where(s.routine_scopes.c.scope_id == _scope_id(engine, "other"))
                .values(linked_at=None)
            )
        )

    assert store.links_for(["rtn_1", "rtn_ghost"]) == {
        "rtn_1": {"blizzard": _NOW, "other": None},
        "rtn_ghost": {},
    }


def test_list_routines_returns_the_linked_routine_ids(tmp_path: Path) -> None:
    store, _, engine = _routine_scope_store(tmp_path)

    assert store.list_routines(_scope_id(engine, "blizzard")) == ["rtn_1"]


def test_list_routines_orders_by_routine_id(tmp_path: Path) -> None:
    routine_store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    _create(routine_store, _routine(project, routine_id="rtn_b", slug="b", name="b"))
    _create(routine_store, _routine(project, routine_id="rtn_a", slug="a", name="a"))
    store = RoutineScopeStore(hub_store_connections(engine))

    assert store.list_routines(_scope_id(engine, "blizzard")) == ["rtn_a", "rtn_b"]


def test_list_routines_for_an_unlinked_scope_is_empty(tmp_path: Path) -> None:
    store, _, engine = _routine_scope_store(tmp_path)

    assert store.list_routines(_scope_id(engine, "other")) == []


def test_unlinking_a_pair_leaves_its_findings_readable(tmp_path: Path) -> None:
    """A finding recorded under a `(routine, scope)` pair stays readable through
    `FindingStore.list_for` after that pair is unlinked — no finding read joins through
    `routine_scopes`."""
    scope_store, routine, engine = _routine_scope_store(tmp_path)
    project = default_project(engine)
    finding_store = FindingStore(hub_store_connections(engine))
    linked = _relink(scope_store, routine, "other", link=True)
    finding_store.add(
        "fnd_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="other",
        class_="style",
        locus="src/example.py:1",
        summary="an example finding",
        introduced=None,
        at=_NOW,
    )

    _relink(scope_store, linked, "other", link=False)

    assert scope_store.list_scopes("rtn_1") == ["blizzard"]
    assert [f.finding_id for f in finding_store.list_for(project, "nightly", "other")] == ["fnd_1"]


def test_a_create_losing_the_slug_to_a_concurrent_one_raises_slug_taken(tmp_path: Path) -> None:
    store, project = _store(tmp_path)
    _create(store, _routine(project, routine_id="rtn_1", slug="nightly", name="nightly"))

    with pytest.raises(RoutineSlugTakenError) as raised:
        _create(store, _routine(project, routine_id="rtn_2", slug="nightly", name="Nightly"))

    assert raised.value.slug == "nightly"
    assert store.get("rtn_2") is None
