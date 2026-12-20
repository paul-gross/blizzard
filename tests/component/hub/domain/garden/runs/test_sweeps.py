"""``GardenSweepsService`` — a routine's last-swept table and
measurement series, wired with real ``GardenSweepsStore``, ``ScopeStore``, and
``RoutineScopeStore`` collaborators over sqlite-on-disk, doubles only at the clock.
Proves the declared-set-coverage rule end to end: real scopes, real routine_scopes
links, real lifecycle facts, real ``finding_sets``/``artifacts`` rows."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import insert

from tests.support.scaffolding import default_project, hub_store_connections, migrate_to, seed_chunk, seed_graph, stamp
from winter_fleet.hub.domain.garden.routines import Routine
from winter_fleet.hub.domain.garden.runs.sweeps import GardenSweepsService
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.garden_sweeps_store import GardenSweepsStore
from winter_fleet.hub.store.internal.routine_scope_store import RoutineScopeStore
from winter_fleet.hub.store.internal.scope_store import ScopeStore

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)
_SINCE = datetime(2026, 1, 1, tzinfo=UTC)
_UNTIL = datetime(2026, 1, 15, tzinfo=UTC)


def _routine(engine: sa.Engine, *, routine_id: str = "rtn_1", default_scope_slug: str = "blizzard") -> Routine:
    return Routine(
        routine_id=routine_id,
        slug="nightly",
        name="nightly",
        graph_name="alpha",
        default_scope_slug=default_scope_slug,
        created_at=_NOW,
        project_id=default_project(engine),
    )


def _seed_routine(conn: sa.Connection, routine: Routine) -> None:
    conn.execute(
        insert(s.routines).values(
            stamp(
                s.routines,
                routine_id=routine.routine_id,
                slug=routine.slug,
                name=routine.name,
                graph_name=routine.graph_name,
                default_scope_slug=routine.default_scope_slug,
                default_model=json.dumps([]),
                default_effort=None,
                created_at=routine.created_at,
            )
        )
    )


def _link(conn: sa.Connection, routine_id: str, scope_slug: str) -> None:
    conn.execute(insert(s.routine_scopes).values(stamp(s.routine_scopes, routine_id=routine_id, scope_slug=scope_slug)))


def _seed_artifact(conn: sa.Connection, artifact_id: str, *, chunk_id: str, produced_at: datetime) -> None:
    conn.execute(
        insert(s.artifacts).values(
            stamp(
                s.artifacts,
                artifact_id=artifact_id,
                chunk_id=chunk_id,
                node_id="nd_1",
                node_name="survey",
                epoch=1,
                name="findings",
                kind="asset",
                data="[]",
                produced_at=produced_at,
                seq=1,
            )
        )
    )


def _seed_finding_set(
    conn: sa.Connection,
    finding_set_id: str,
    *,
    artifact_id: str,
    chunk_id: str,
    scope_slug: str,
    routine_name: str,
    revisions: dict[str, str],
    measurement: str | None,
) -> None:
    conn.execute(
        insert(s.finding_sets).values(
            stamp(
                s.finding_sets,
                finding_set_id=finding_set_id,
                artifact_id=artifact_id,
                chunk_id=chunk_id,
                scope_slug=scope_slug,
                routine_name=routine_name,
                revisions=json.dumps(revisions),
                measurement=measurement,
            )
        )
    )


def _service(engine: sa.Engine) -> GardenSweepsService:
    connections = hub_store_connections(engine)
    return GardenSweepsService(
        repo=GardenSweepsStore(connections),
        scopes=ScopeStore(connections),
        routine_scopes=RoutineScopeStore(connections),
    )


def _seed_common(conn: sa.Connection, routine: Routine) -> None:
    seed_graph(conn, "gr_1", at=_NOW)
    seed_chunk(conn, "ch_1", graph_id="gr_1", at=_NOW)
    conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="blizzard", description="", created_at=_NOW)))
    _seed_routine(conn, routine)
    _link(conn, routine.routine_id, "blizzard")


def test_a_scope_with_no_finding_set_reads_never(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    routine = _routine(engine)
    with engine.begin() as conn:
        _seed_common(conn, routine)
    service = _service(engine)

    sweeps = service.sweeps(routine, since=_SINCE, until=_UNTIL)

    (row,) = sweeps.last_swept
    assert row.scope_slug == "blizzard"
    assert row.finding_set_id is None


def test_the_newest_set_by_produced_at_is_reported(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    routine = _routine(engine)
    with engine.begin() as conn:
        _seed_common(conn, routine)
        _seed_artifact(conn, "art_1", chunk_id="ch_1", produced_at=datetime(2026, 1, 2, tzinfo=UTC))
        _seed_artifact(conn, "art_2", chunk_id="ch_1", produced_at=datetime(2026, 1, 9, tzinfo=UTC))
        _seed_finding_set(
            conn,
            "fins_1",
            artifact_id="art_1",
            chunk_id="ch_1",
            scope_slug="blizzard",
            routine_name="nightly",
            revisions={"blizzard": "aaa"},
            measurement=None,
        )
        _seed_finding_set(
            conn,
            "fins_2",
            artifact_id="art_2",
            chunk_id="ch_1",
            scope_slug="blizzard",
            routine_name="nightly",
            revisions={"blizzard": "bbb"},
            measurement=None,
        )
    service = _service(engine)

    sweeps = service.sweeps(routine, since=_SINCE, until=_UNTIL)

    (row,) = sweeps.last_swept
    assert row.finding_set_id == "fins_2"
    assert row.produced_at == datetime(2026, 1, 9, tzinfo=UTC)
    assert row.revisions == {"blizzard": "bbb"}


def test_last_swept_covers_the_declared_set_scoped_by_link_and_retirement(tmp_path: Path) -> None:
    """A linked, non-retired scope never swept reads `never`; an unlinked scope
    is omitted regardless of retirement or of its own sweep history; a linked, retired
    scope keeps its row if this routine swept it, but is omitted if it never was."""
    _, engine = migrate_to(tmp_path, "head")
    routine = _routine(engine, default_scope_slug="linked-never-swept")
    linked_slugs = ("linked-never-swept", "linked-retired-swept", "linked-retired-never-swept")
    retired_slugs = ("linked-retired-swept", "linked-retired-never-swept", "not-linked-retired")
    all_slugs = (*linked_slugs, "not-linked", "not-linked-swept", "not-linked-retired")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_1", graph_id="gr_1", at=_NOW)
        for slug in all_slugs:
            conn.execute(insert(s.scopes).values(stamp(s.scopes, slug=slug, description="", created_at=_NOW)))
        for slug in retired_slugs:
            conn.execute(
                insert(s.scope_lifecycle_facts).values(
                    stamp(s.scope_lifecycle_facts, slug=slug, retired=True, set_at=_NOW, set_by="operator")
                )
            )
        _seed_routine(conn, routine)
        for slug in linked_slugs:
            _link(conn, routine.routine_id, slug)
        for artifact_id, finding_set_id, scope_slug in (
            ("art_1", "fins_1", "linked-retired-swept"),
            # Swept while this routine still had it linked, but unlinked before this
            # read — a stale fact must not resurface a scope no longer in the set.
            ("art_2", "fins_2", "not-linked-swept"),
        ):
            _seed_artifact(conn, artifact_id, chunk_id="ch_1", produced_at=datetime(2026, 1, 2, tzinfo=UTC))
            _seed_finding_set(
                conn,
                finding_set_id,
                artifact_id=artifact_id,
                chunk_id="ch_1",
                scope_slug=scope_slug,
                routine_name="nightly",
                revisions={},
                measurement=None,
            )
    service = _service(engine)

    sweeps = service.sweeps(routine, since=_SINCE, until=_UNTIL)

    assert {row.scope_slug for row in sweeps.last_swept} == {"linked-never-swept", "linked-retired-swept"}


def test_the_measurement_series_is_windowed_while_last_swept_is_not(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    routine = _routine(engine)
    with engine.begin() as conn:
        _seed_common(conn, routine)
        _seed_artifact(conn, "art_old", chunk_id="ch_1", produced_at=datetime(2025, 1, 1, tzinfo=UTC))
        _seed_finding_set(
            conn,
            "fins_old",
            artifact_id="art_old",
            chunk_id="ch_1",
            scope_slug="blizzard",
            routine_name="nightly",
            revisions={},
            measurement="a sweep from long ago",
        )
    service = _service(engine)

    sweeps = service.sweeps(routine, since=_SINCE, until=_UNTIL)

    assert sweeps.measurements == []
    (row,) = sweeps.last_swept
    assert row.finding_set_id == "fins_old"
    assert row.produced_at == datetime(2025, 1, 1, tzinfo=UTC)


def _seed_set(
    conn: sa.Connection,
    n: str,
    *,
    produced_at: datetime,
    scope_slug: str = "blizzard",
    measurement: str | None = None,
    finding_set_id: str | None = None,
) -> None:
    _seed_artifact(conn, f"art_{n}", chunk_id="ch_1", produced_at=produced_at)
    _seed_finding_set(
        conn,
        finding_set_id or f"fins_{n}",
        artifact_id=f"art_{n}",
        chunk_id="ch_1",
        scope_slug=scope_slug,
        routine_name="nightly",
        revisions={},
        measurement=measurement,
    )


def test_a_tie_on_produced_at_breaks_on_the_higher_finding_set_id(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    routine = _routine(engine)
    tied = datetime(2026, 1, 5, tzinfo=UTC)
    with engine.begin() as conn:
        _seed_common(conn, routine)
        _seed_set(conn, "a", produced_at=tied, finding_set_id="fins_a")
        _seed_set(conn, "b", produced_at=tied, finding_set_id="fins_b")

    sweeps = _service(engine).sweeps(routine, since=_SINCE, until=_UNTIL)

    assert sweeps.last_swept[0].finding_set_id == "fins_b"


def test_the_newest_set_is_reported_per_scope_whatever_the_insert_order(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    routine = _routine(engine)
    with engine.begin() as conn:
        _seed_common(conn, routine)
        _seed_set(conn, "1", produced_at=datetime(2026, 1, 9, tzinfo=UTC))
        _seed_set(conn, "2", produced_at=datetime(2026, 1, 2, tzinfo=UTC))
        _seed_set(conn, "3", produced_at=datetime(2026, 1, 5, tzinfo=UTC))

    sweeps = _service(engine).sweeps(routine, since=_SINCE, until=_UNTIL)

    (row,) = sweeps.last_swept
    assert row.finding_set_id == "fins_1"


def test_measurements_are_cut_to_the_half_open_window_in_produced_at_order(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    routine = _routine(engine)
    with engine.begin() as conn:
        _seed_common(conn, routine)
        _seed_set(conn, "1", produced_at=datetime(2026, 1, 9, tzinfo=UTC), measurement="second")
        _seed_set(conn, "2", produced_at=_SINCE, measurement="first")
        _seed_set(conn, "3", produced_at=_UNTIL, measurement="excluded: the window is open at until")
        _seed_set(conn, "4", produced_at=datetime(2026, 1, 10, tzinfo=UTC), measurement=None)

    sweeps = _service(engine).sweeps(routine, since=_SINCE, until=_UNTIL)

    assert [m.measurement for m in sweeps.measurements] == ["first", "second"]
