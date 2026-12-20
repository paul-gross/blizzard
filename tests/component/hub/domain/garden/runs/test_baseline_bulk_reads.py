"""``GET /api/routines/{id}/baselines`` reads its landings in a fixed number of statements (component tier).

The endpoint answers one baseline per swept scope, each with a landed-since count per repo — one
set-keyed read for every ``(repo, since)`` pair (`bzh:page-bounded-read`), so the statement count is
equal at one scope over one repo and at many scopes over many repos, and every count is as seeded."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Connection, insert

from tests.support.hub_node_artifacts import record_landing
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    chunk_stores,
    chunk_unit,
    count_queries,
    default_project,
    hub_store_connections,
    seed_chunk,
    seed_graph,
    stamp,
)
from winter_fleet.foundation.ids import Id
from winter_fleet.hub.domain.chunk.model import decide_close_enqueue
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingSetStore

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)

_GRAPH = """
name: alpha
entry: build
nodes:
  build:
    executor: runner
    prompt: do the work
    judgement:
      prompt: judge it
      choices:
        pass:
          description: it works
          to: done
"""


def _seed_artifact(conn: Connection, artifact_id: str, *, chunk_id: str, seq: int) -> None:
    conn.execute(
        insert(s.artifacts).values(
            stamp(
                s.artifacts,
                artifact_id=artifact_id,
                chunk_id=chunk_id,
                node_id="nd_1",
                node_name="survey",
                epoch=1,
                name=f"findings-{seq}",
                kind="asset",
                data="[]",
                produced_at=_NOW,
                seq=seq,
            )
        )
    )


def seed_swept_routine(
    tmp_path: Path, *, scopes: int, repos: int
) -> tuple[HubHarness, str, dict[tuple[str, str], int]]:
    """A hub whose routine swept ``scopes`` scopes (the ``k``-th at ``_NOW + k`` hours) over ``repos`` repos, with
    ``k + r + 1`` landings of repo ``r`` after the ``k``-th sweep. Returns the hub, the routine id, and the
    ``(scope, repo) -> landed_since`` the endpoint must report."""
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH}).status_code == 201
    created = hub.client.post(
        "/api/routines",
        json={
            "slug": "nightly",
            "name": "nightly",
            "graph_name": "alpha",
            "default_scope_slug": "scope-0",
            "default_model": [],
            "default_effort": None,
        },
    )
    assert created.status_code == 201, created.text
    routine_id = created.json()["routine_id"]
    project = default_project(hub.engine)
    repo_names = [f"repo-{r}" for r in range(repos)]
    sweep_at = [_NOW + timedelta(hours=k) for k in range(scopes)]
    expected: dict[tuple[str, str], int] = {}
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_sweep", graph_id="gr_1", at=_NOW)
        for n in range(scopes * repos + repos * (repos + 1) // 2 + repos):
            seed_chunk(conn, f"ch_land_{n}", graph_id="gr_1", at=_NOW)
        for k in range(scopes):
            _seed_artifact(conn, f"art_{k}", chunk_id="ch_sweep", seq=k + 1)
        for k in range(1, scopes):  # the routine's own creation minted scope-0
            conn.execute(insert(s.scopes).values(stamp(s.scopes, slug=f"scope-{k}", description="", created_at=_NOW)))
    finding_sets = FindingSetStore(hub_store_connections(hub.engine))
    for k in range(scopes):
        finding_sets.create(
            Id.mint_at("fins", sweep_at[k]).value,
            project_id=project,
            artifact_id=f"art_{k}",
            chunk_id="ch_sweep",
            scope_slug=f"scope-{k}",
            routine_name="nightly",
            revisions=dict.fromkeys(repo_names, f"rev{k}"),
            measurement=None,
        )
    stores = chunk_stores(hub.engine, hub.clock)
    landings = 0
    for r, repo in enumerate(repo_names):
        for hour in range(scopes + r + 1):
            at = _NOW + timedelta(hours=hour, minutes=30)
            landing_chunk = f"ch_land_{landings}"
            landings += 1
            with chunk_unit(hub_store_connections(hub.engine), landing_chunk) as unit:
                record_landing(
                    stores.artifacts,
                    landing_chunk,
                    repo=repo,
                    commit_hash=f"c{landings}",
                    at=at,
                    close_decision=decide_close_enqueue([], lambda _: True),
                    transaction=unit,
                )
            for k in range(scopes):
                if at > sweep_at[k]:
                    expected[(f"scope-{k}", repo)] = expected.get((f"scope-{k}", repo), 0) + 1
    for k in range(scopes):
        for repo in repo_names:
            expected.setdefault((f"scope-{k}", repo), 0)
    return hub, routine_id, expected


def _read(tmp_path: Path, *, scopes: int, repos: int) -> tuple[int, dict[tuple[str, str], int]]:
    tmp_path.mkdir()
    hub, routine_id, expected = seed_swept_routine(tmp_path, scopes=scopes, repos=repos)
    reported: dict[tuple[str, str], int] = {}

    def get() -> None:
        resp = hub.client.get(f"/api/routines/{routine_id}/baselines")
        assert resp.status_code == 200, resp.text
        for baseline in resp.json():
            for repo in baseline["repos"]:
                reported[(baseline["scope_slug"], repo["repo"])] = repo["landed_since"]

    count = count_queries(hub.engine, get)
    assert reported == expected
    return count, reported


def test_baselines_cost_the_same_statements_for_one_scope_and_repo_and_for_many(tmp_path: Path) -> None:
    one, _ = _read(tmp_path / "one", scopes=1, repos=1)
    many, reported = _read(tmp_path / "many", scopes=3, repos=3)

    assert one == many
    assert len(reported) == 9
