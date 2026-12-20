"""``FindingSetStore`` — the finding-set repository (component tier).

Migrated-to-head sqlite-on-disk. Proves three sets from one run (one chunk) are
distinguished by their artifacts — one row per delivered list."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, insert

from tests.support.scaffolding import (
    count_queries,
    count_rows_read,
    default_project,
    hub_store_connections,
    migrate_to,
    seed_chunk,
    seed_graph,
    seed_project,
    stamp,
)
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreError
from winter_fleet.hub.store.internal.finding_store import FindingSetStore

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _seed_artifact(conn: sa.Connection, artifact_id: str, *, chunk_id: str, name: str) -> None:
    conn.execute(
        insert(s.artifacts).values(
            stamp(
                s.artifacts,
                artifact_id=artifact_id,
                chunk_id=chunk_id,
                node_id="nd_1",
                node_name="survey",
                epoch=1,
                name=name,
                kind="asset",
                data="[]",
                produced_at=_NOW,
                seq=1,
            )
        )
    )


def _store(tmp_path: Path) -> tuple[FindingSetStore, Engine]:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_1", graph_id="gr_1", at=_NOW)
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="blizzard", description="", created_at=_NOW)))
        _seed_artifact(conn, "art_1", chunk_id="ch_1", name="findings-billing")
        _seed_artifact(conn, "art_2", chunk_id="ch_1", name="findings-auth")
        _seed_artifact(conn, "art_3", chunk_id="ch_1", name="findings-web")
    return FindingSetStore(hub_store_connections(engine)), engine


def test_create_then_get_round_trips(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    project = default_project(engine)

    created = store.create(
        "fins_1",
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "a1b2c3d"},
        measurement="23 files checked",
    )

    assert store.get("fins_1") == created


def test_get_unknown_id_is_none(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    assert store.get("fins_ghost") is None


def test_three_sets_from_one_run_are_distinguished_by_their_artifacts(tmp_path: Path) -> None:
    """A fanned-out graph's three delivered lists mint three sets, all naming the same
    run (chunk_id), kept apart by their distinct artifact_id."""
    store, engine = _store(tmp_path)
    project = default_project(engine)

    store.create(
        "fins_1",
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )
    store.create(
        "fins_2",
        project_id=project,
        artifact_id="art_2",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )
    store.create(
        "fins_3",
        project_id=project,
        artifact_id="art_3",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )

    sets = store.list_for_chunk("ch_1")

    assert {fs.finding_set_id for fs in sets} == {"fins_1", "fins_2", "fins_3"}
    assert {fs.artifact_id for fs in sets} == {"art_1", "art_2", "art_3"}


def test_a_second_set_on_the_same_artifact_is_refused(tmp_path: Path) -> None:
    """One set per delivered list — the unique FK on `artifact_id` is the backstop."""
    store, engine = _store(tmp_path)
    project = default_project(engine)
    store.create(
        "fins_1",
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )

    with pytest.raises(HubStoreError):
        store.create(
            "fins_2",
            project_id=project,
            artifact_id="art_1",
            chunk_id="ch_1",
            scope_slug="blizzard",
            routine_name="gardening",
            revisions={},
            measurement=None,
        )


def test_newest_for_routine_scope_orders_by_finding_set_id_descending(tmp_path: Path) -> None:
    """The baseline read — `fins_<ULID>` is monotonic in mint instant, so
    the lexically-newest id is the newest set, with no timestamp column to sort by."""
    store, engine = _store(tmp_path)
    project = default_project(engine)
    store.create(
        "fins_01A",
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "old"},
        measurement=None,
    )
    store.create(
        "fins_02B",
        project_id=project,
        artifact_id="art_2",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "new"},
        measurement=None,
    )

    newest = store.newest_for_routine_scope(project, "gardening", "blizzard")

    assert newest is not None
    assert newest.finding_set_id == "fins_02B"
    assert newest.revisions == {"blizzard": "new"}


def test_newest_for_routine_scope_is_none_when_the_pair_never_recorded_one(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    project = default_project(engine)
    assert store.newest_for_routine_scope(project, "gardening", "blizzard") is None


def test_newest_for_routine_scope_ignores_a_different_routine_or_scope(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    project = default_project(engine)
    with engine.begin() as conn:
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="web", description="", created_at=_NOW)))
    store.create(
        "fins_01A",
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "mine"},
        measurement=None,
    )
    store.create(
        "fins_02B",
        project_id=project,
        artifact_id="art_2",
        chunk_id="ch_1",
        scope_slug="web",
        routine_name="gardening",
        revisions={"web": "newer"},
        measurement=None,
    )

    newest = store.newest_for_routine_scope(project, "gardening", "blizzard")

    assert newest is not None
    assert newest.finding_set_id == "fins_01A"
    assert newest.revisions == {"blizzard": "mine"}
    assert store.newest_for_routine_scope(project, "other-routine", "blizzard") is None


def test_newest_by_scope_for_routine_returns_one_entry_per_scope(tmp_path: Path) -> None:
    """The routine-baselines batched read — one row per scope, the
    newest by `finding_set_id`."""
    store, engine = _store(tmp_path)
    project = default_project(engine)
    with engine.begin() as conn:
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="web", description="", created_at=_NOW)))
        _seed_artifact(conn, "art_4", chunk_id="ch_1", name="findings-web-2")
    store.create(
        "fins_01A",
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "old"},
        measurement=None,
    )
    store.create(
        "fins_02B",
        project_id=project,
        artifact_id="art_2",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "new"},
        measurement=None,
    )
    store.create(
        "fins_03C",
        project_id=project,
        artifact_id="art_4",
        chunk_id="ch_1",
        scope_slug="web",
        routine_name="gardening",
        revisions={"web": "abc"},
        measurement=None,
    )

    sets = store.newest_by_scope_for_routine(project, "gardening")

    assert {fs.scope_slug: fs.finding_set_id for fs in sets} == {"blizzard": "fins_02B", "web": "fins_03C"}


def test_newest_by_scope_for_routine_ignores_a_different_routine(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    project = default_project(engine)
    store.create(
        "fins_1",
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )

    assert store.newest_by_scope_for_routine(project, "other-routine") == []


def _plant(store: FindingSetStore, engine: Engine, project: str, routine: str, scope: str, finding_set_id: str) -> None:
    artifact = f"art_{finding_set_id}"
    with engine.begin() as conn:
        _seed_artifact(conn, artifact, chunk_id="ch_1", name=f"findings-{finding_set_id}")
    store.create(
        finding_set_id,
        project_id=project,
        artifact_id=artifact,
        chunk_id="ch_1",
        scope_slug=scope,
        routine_name=routine,
        revisions={},
        measurement=None,
    )


def _plurals_world(tmp_path: Path, *, depth: int) -> tuple[FindingSetStore, Engine, str, str]:
    store, engine = _store(tmp_path)
    first = default_project(engine)
    with engine.begin() as conn:
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="web", description="", created_at=_NOW)))
    second = str(seed_project(engine, "second"))
    with engine.begin() as conn:
        for slug in ("blizzard", "web"):
            conn.execute(
                insert(s.scopes).values(stamp(s.scopes, slug=slug, description="", created_at=_NOW, project_id=second))
            )
    for n in range(depth):
        for project in (first, second):
            for routine in ("gardening", "sweep"):
                for scope in ("blizzard", "web"):
                    _plant(store, engine, project, routine, scope, f"fins_{n:02d}_{project[-4:]}_{routine}_{scope}")
    return store, engine, first, second


def test_newest_by_scope_for_routines_matches_the_singular_and_never_crosses_pairs(tmp_path: Path) -> None:
    store, _, first, second = _plurals_world(tmp_path, depth=3)

    keys = [(first, "gardening"), (second, "sweep")]
    found = store.newest_by_scope_for_routines(keys)

    assert set(found) == set(keys)
    for project, routine in keys:
        assert sorted(found[(project, routine)], key=lambda fs: fs.scope_slug) == sorted(
            store.newest_by_scope_for_routine(project, routine), key=lambda fs: fs.scope_slug
        )
        assert all(fs.project_id == project and fs.routine_name == routine for fs in found[(project, routine)])


def test_newest_by_scope_for_routines_drops_a_pair_with_no_sets(tmp_path: Path) -> None:
    store, _, first, _ = _plurals_world(tmp_path, depth=1)

    assert set(store.newest_by_scope_for_routines([(first, "gardening"), (first, "never-ran")])) == {
        (first, "gardening")
    }


def test_newest_by_scope_for_routines_issues_no_statement_for_no_keys(tmp_path: Path) -> None:
    store, engine, _, _ = _plurals_world(tmp_path, depth=1)

    assert store.newest_by_scope_for_routines([]) == {}
    assert count_queries(engine, lambda: store.newest_by_scope_for_routines([])) == 0


def test_newest_by_scope_for_routines_stays_correct_across_a_lowered_batch_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, engine, first, second = _plurals_world(tmp_path, depth=2)
    keys = [(first, "gardening"), (first, "sweep"), (second, "gardening"), (second, "sweep")]
    whole = {
        key: sorted(v, key=lambda fs: fs.scope_slug) for key, v in store.newest_by_scope_for_routines(keys).items()
    }
    whole_count = count_queries(engine, lambda: store.newest_by_scope_for_routines(keys))

    monkeypatch.setattr(batching_module, "BATCH_SIZE", 2)

    split = {
        key: sorted(v, key=lambda fs: fs.scope_slug) for key, v in store.newest_by_scope_for_routines(keys).items()
    }
    assert split == whole
    assert count_queries(engine, lambda: store.newest_by_scope_for_routines(keys)) == 2 * whole_count


def test_newest_by_scope_for_routines_statements_are_flat_across_pair_count(tmp_path: Path) -> None:
    store, engine, first, second = _plurals_world(tmp_path, depth=1)

    one = count_queries(engine, lambda: store.newest_by_scope_for_routines([(first, "gardening")]))
    four = count_queries(
        engine,
        lambda: store.newest_by_scope_for_routines(
            [(first, "gardening"), (first, "sweep"), (second, "gardening"), (second, "sweep")]
        ),
    )

    assert one == four


def test_newest_by_scope_for_routines_rows_read_do_not_grow_with_history(tmp_path: Path) -> None:
    shallow_store, shallow_engine, first, _ = _plurals_world(tmp_path / "shallow", depth=1)
    deep_store, deep_engine, deep_first, _ = _plurals_world(tmp_path / "deep", depth=6)

    shallow = count_rows_read(
        shallow_engine, lambda: shallow_store.newest_by_scope_for_routines([(first, "gardening")])
    )
    deep = count_rows_read(deep_engine, lambda: deep_store.newest_by_scope_for_routines([(deep_first, "gardening")]))

    assert deep == shallow
