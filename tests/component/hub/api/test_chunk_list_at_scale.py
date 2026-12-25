"""``GET /api/chunks`` walked to its end over a 5,000-chunk store, mostly finished long ago (component tier).

The pages ``winter hub chunk list`` asks for — 100 rows, with and without the board window, with and without a
project — follow ``next_cursor`` to the end: the full walk names every chunk exactly once, and the windowed walk
names exactly the live chunks, the recently finished ones, and the floor."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from tests.support.chunk_world import OLD, done_by_transition, hub_with_graph, mint, transition
from tests.support.scaffolding import HubHarness, default_tenant, seed_project
from winter_fleet.hub.api.chunks import BOARD_DONE_FLOOR
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.store import schema as s

TOTAL = 5000
PAGE = 100
LIVE = 40
RECENT = 20


def _seed(hub: HubHarness) -> tuple[list[str], set[str], set[str]]:
    """``TOTAL`` chunks: ``LIVE`` live, ``RECENT`` finished an hour or so back, and the rest finished a month or more
    back, alternately by a terminal transition and by an operator completion. Returns every id, the live ids, and
    the recent ids."""
    live = {f"ch_live_{i:04d}" for i in range(LIVE)}
    for i, chunk_id in enumerate(sorted(live)):
        mint(hub, chunk_id, ago=timedelta(hours=2, minutes=i))
        transition(hub, chunk_id, "nd_1", epoch=1, ago=timedelta(minutes=i))
    recent = {f"ch_recent_{i:04d}" for i in range(RECENT)}
    for i, chunk_id in enumerate(sorted(recent)):
        done_by_transition(hub, chunk_id, ago=timedelta(hours=1, minutes=i))
    # The old finished chunks go in as bulk rows copied from one minted chunk: the facts a done chunk carries,
    # without a transaction per chunk.
    with hub.engine.begin() as conn:
        template = dict(
            conn.execute(
                select(s.chunks).where(
                    s.chunks.c.tenant_id == default_tenant(hub.engine), s.chunks.c.chunk_id == min(live)
                )
            )
            .mappings()
            .one()
        )
    now = hub.clock.now()
    old = [f"ch_old_{i:05d}" for i in range(TOTAL - LIVE - RECENT)]
    chunks: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    completions: list[dict[str, Any]] = []
    for i, chunk_id in enumerate(old):
        finished = now - OLD - timedelta(minutes=i)
        chunks.append(template | {"chunk_id": chunk_id, "minted_at": finished - timedelta(hours=1)})
        if i % 2:
            completions.append(
                {
                    "chunk_id": chunk_id,
                    "completed_at": finished,
                    "completed_by": "op",
                    "tenant_id": template["tenant_id"],
                }
            )
            continue
        for epoch, node, at in ((1, "nd_1", finished - timedelta(minutes=30)), (2, RESERVED_TERMINAL, finished)):
            transitions.append(
                {
                    "transition_id": f"tr_{chunk_id}_{epoch}",
                    "chunk_id": chunk_id,
                    "graph_id": "gr_1",
                    "from_node_id": None,
                    "to_node_id": node,
                    "epoch": epoch,
                    "runner_id": "r",
                    "recorded_at": at,
                    "tenant_id": template["tenant_id"],
                }
            )
    with hub.engine.begin() as conn:
        conn.execute(insert(s.chunks), chunks)
        conn.execute(insert(s.transitions), transitions)
        conn.execute(insert(s.chunk_completed), completions)
    return sorted(live | recent | set(old)), live, recent


def _walk(hub: HubHarness, **params: str | bool) -> tuple[list[str], int]:
    """Every chunk id the walk names, in order, and how many pages it took."""
    ids: list[str] = []
    pages = 0
    cursor: str | None = None
    while True:
        query: dict[str, str | int | bool] = {"limit": PAGE, **params}
        if cursor is not None:
            query["cursor"] = cursor
        resp = hub.client.get("/api/chunks", params=query)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        pages += 1
        ids += [c["chunk_id"] for c in body["chunks"]]
        cursor = body["next_cursor"]
        if cursor is None:
            return ids, pages


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[HubHarness, list[str], set[str], set[str], str]:
    hub = hub_with_graph(Path(tmp_path_factory.mktemp("scale")))
    everything, live, recent = _seed(hub)
    beta = seed_project(hub.engine, "beta")
    with hub.engine.begin() as conn:
        conn.execute(
            update(s.chunks)
            .where(s.chunks.c.tenant_id == default_tenant(hub.engine), s.chunks.c.chunk_id.in_(everything[::20]))
            .values(project_id=beta)
        )
    return hub, everything, live, recent, beta


def test_the_full_walk_names_every_chunk_exactly_once(
    world: tuple[HubHarness, list[str], set[str], set[str], str],
) -> None:
    hub, everything, *_ = world
    ids, pages = _walk(hub)
    assert len(ids) == len(set(ids)) == TOTAL
    assert sorted(ids) == everything
    assert pages == TOTAL // PAGE


def test_the_windowed_walk_names_the_board_set(
    world: tuple[HubHarness, list[str], set[str], set[str], str],
) -> None:
    hub, _, live, recent, _ = world
    ids, pages = _walk(hub, board_window=True)
    assert len(ids) == len(set(ids))
    assert set(ids) == live | recent  # the recent ones fill the floor
    assert RECENT >= BOARD_DONE_FLOOR
    # The store leaves the settled done chunks out of the window itself, so the board set fits one page.
    assert pages == 1


def test_a_project_narrows_both_walks(world: tuple[HubHarness, list[str], set[str], set[str], str]) -> None:
    hub, everything, live, recent, beta = world
    mine = set(everything[::20])
    ids, _ = _walk(hub, project=beta)
    assert len(ids) == len(set(ids)) and set(ids) == mine
    windowed, _ = _walk(hub, project=beta, board_window=True)
    assert len(windowed) == len(set(windowed))
    old = sorted(mine - live - recent)  # a lower old index finished later
    newest_old = set(old[: max(0, BOARD_DONE_FLOOR - len(mine & recent))])
    assert set(windowed) == (mine & (live | recent)) | newest_old
