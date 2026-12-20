"""``RoutineBaselineService`` over real stores:
a delivered garden finding set and a chunk landing after it, joined purely on the repo
names each side independently holds — the one join rests on."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Connection, insert

from tests.support.hub_node_artifacts import record_landing
from tests.support.scaffolding import (
    chunk_stores,
    chunk_unit,
    default_project,
    hub_store_connections,
    migrate_to,
    seed_chunk,
    seed_graph,
    stamp,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.ids import Id
from winter_fleet.hub.domain.chunk.model import decide_close_enqueue
from winter_fleet.hub.domain.garden.routines import Routine
from winter_fleet.hub.domain.garden.runs.baselines import RepoLandings, RoutineBaselineService
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingSetStore

_PROJECT = "proj_test"
_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)
_ROUTINE = Routine(
    routine_id="rtn_1",
    slug="gardening",
    name="gardening",
    graph_name="default",
    default_scope_slug="blizzard",
    created_at=_NOW,
    project_id=_PROJECT,
)


def _seed_artifact(conn: Connection, artifact_id: str, *, chunk_id: str) -> None:
    conn.execute(
        insert(s.artifacts).values(
            stamp(
                s.artifacts,
                artifact_id=artifact_id,
                chunk_id=chunk_id,
                node_id="nd_1",
                node_name="survey",
                epoch=1,
                name="findings-blizzard",
                kind="asset",
                data="[]",
                produced_at=_NOW,
                seq=1,
            )
        )
    )


def test_landed_since_joins_the_finding_sets_repo_names_against_delivery(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    project = default_project(engine)
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_1", graph_id="gr_1", at=_NOW)
        seed_chunk(conn, "ch_2", graph_id="gr_1", at=_NOW)
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="blizzard", description="", created_at=_NOW)))
        _seed_artifact(conn, "art_1", chunk_id="ch_1")

    baseline_at = _NOW
    finding_set_id = Id.mint_at("fins", baseline_at).value
    FindingSetStore(hub_store_connections(engine)).create(
        finding_set_id,
        project_id=project,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "a1b2c3d"},
        measurement=None,
    )
    stores = chunk_stores(engine, FixedClock(instant=_NOW))
    delivery = stores.delivery
    with chunk_unit(hub_store_connections(engine), "ch_2") as unit:
        record_landing(
            stores.artifacts,
            "ch_2",
            repo="blizzard",
            commit_hash="e4f5",
            at=baseline_at + timedelta(hours=1),
            close_decision=decide_close_enqueue([], lambda _: True),
            transaction=unit,
        )
    with chunk_unit(hub_store_connections(engine), "ch_2") as unit:
        record_landing(
            stores.artifacts,
            "ch_2",
            repo="other-repo",
            commit_hash="9988",
            at=baseline_at + timedelta(hours=1),
            close_decision=decide_close_enqueue([], lambda _: True),
            transaction=unit,
        )

    service = RoutineBaselineService(finding_sets=FindingSetStore(hub_store_connections(engine)), delivery=delivery)
    baselines = service.baselines_for(replace(_ROUTINE, project_id=project))

    assert len(baselines) == 1
    baseline = baselines[0]
    assert baseline.finding_set_id == finding_set_id
    assert baseline.recorded_at == baseline_at
    assert baseline.repos == [RepoLandings(repo="blizzard", revision="a1b2c3d", landed_since=1)]


def test_a_never_swept_routine_yields_no_baselines(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_1", graph_id="gr_1", at=_NOW)

    delivery = chunk_stores(engine, FixedClock(instant=_NOW)).delivery
    service = RoutineBaselineService(finding_sets=FindingSetStore(hub_store_connections(engine)), delivery=delivery)

    assert service.baselines_for(_ROUTINE) == []
