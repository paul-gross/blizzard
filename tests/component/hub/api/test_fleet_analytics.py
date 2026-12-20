"""``GET /api/fleet/chunks/{chunk_id}/analytics/...`` — a worker's own routine-run read
of the six operator counts/spend summaries over a window it names.
Component tier: each route renders the identical rows the matching operator route
renders for the same window, reusing its own query criteria and response-shaping
helpers rather than a second aggregation; ``since`` is required (422 unset); a chunk
with no run context, and an unknown chunk, both 404; and the operator counts/spend
routes still refuse a runner principal (the existing sweep in ``tests/component/hub/api/test_analytics_events.py``
/ ``tests/component/hub/api/test_analytics_spend.py`` stands unchanged)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_project,
    hub_store_connections,
    mint_graph,
    seed_scope,
    seed_work_item,
)
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.domain.garden.run_context import RunContext
from winter_fleet.hub.domain.observability.analytics.derivation import EventDerivationReconciler
from winter_fleet.hub.store.internal.run_context_store import RunContextStore

_NOW = datetime(2026, 9, 2, 12, 0, 0, tzinfo=UTC)
_ROUTINE = "nightly"
_SCOPE = "blizzard"
_GRAPH_ID = "gr_analytics"
#: A second mint of the same graph name, with its own node id — what `by_name` folds back together.
_REMINT_GRAPH_ID = "gr_analytics_remint"
_NODE_ID = "nd_build"
_REMINT_NODE_ID = "nd_build_remint"
_GRAPH_NAME = "adv"

#: Every fleet analytics route this module holds to the same-rows/404/422 sweeps.
_COUNTS_ROUTES = [
    "counts/files",
    "counts/skills",
    "counts/agent-types",
    "counts/nodes",
]
_SPEND_ROUTES = ["spend/nodes", "spend/graphs"]
_ROUTES = _COUNTS_ROUTES + _SPEND_ROUTES

#: The matching operator route for each fleet suffix — "same rows" is proven against these.
_OPERATOR_PATH = {
    "counts/files": "/api/analytics/counts/files",
    "counts/skills": "/api/analytics/counts/skills",
    "counts/agent-types": "/api/analytics/counts/agent-types",
    "counts/nodes": "/api/analytics/counts/nodes",
    "spend/nodes": "/api/analytics/spend/nodes",
    "spend/graphs": "/api/analytics/spend/graphs",
}


def _seed_chunk(hub: HubHarness, *, with_run_context: bool = True) -> str:
    """A work item with its own resting chunk, plus a recorded run context for it
    unless ``with_run_context`` is False — the chunk id the route resolves through."""
    store_connections = hub_store_connections(hub.engine)
    mint_graph(hub.engine, _GRAPH_ID, name=_GRAPH_NAME, nodes={_NODE_ID: "build"}, at=_NOW)
    item = seed_work_item(store_connections, graph_id=_GRAPH_ID, author=WorkItemAuthor.user("u_1"), at=_NOW)
    if with_run_context:
        seed_scope(store_connections, _SCOPE, at=_NOW)
        RunContextStore(store_connections).record(
            item.work_item_id,
            RunContext(
                project_id=default_project(hub.engine), routine_name=_ROUTINE, scope_slug=_SCOPE, mode="dry_run"
            ),
        )
    return f"ch_{item.ref}"


def _push_usage(hub: HubHarness, *, chunk_id: str, node_id: str, epoch: int, seq: int, cost_usd: float) -> None:
    payload = {
        "chunk_id": chunk_id,
        "node_id": node_id,
        "epoch": epoch,
        "kind": "spawn",
        "model": "claude-opus-4-8",
        "input_tokens": 100,
        "output_tokens": 50,
        "cache_read_tokens": 10,
        "cache_create_tokens": 5,
        "cost_usd": cost_usd,
    }
    resp = hub.client.post(
        "/api/fleet/events",
        json={"runner_id": "r1", "facts": [{"seq": seq, "kind": "usage.recorded", "payload": payload}]},
    )
    assert resp.status_code == 200, resp.text


def _tool_turn(index: int, name: str, input: dict[str, object], *, timestamp: str) -> dict[str, object]:
    return {
        "index": index,
        "kind": "tool",
        "timestamp": timestamp,
        "text": "",
        "tool": {
            "name": name,
            "input": input,
            "input_unparsed": None,
            "input_shape": "object",
            "tool_use_id": f"t{index}",
            "output": None,
            "output_truncated": False,
        },
        "thinking_redacted": False,
        "sidechain": None,
        "truncated": False,
    }


def _push_transcript(hub: HubHarness, *, chunk_id: str, node_id: str, segment_id: str = "sg_1", seq: int = 1) -> None:
    spawn = _tool_turn(2, "Agent", {"subagent_type": "explorer"}, timestamp="2026-08-12T11:00:00Z")
    # A sidechain under the spawn (the agent-types row): a main-lane
    # spawn's own `agent_type` column is unset (tests/component/hub/api/test_analytics_events.py's own
    # `test_counts_by_agent_type_is_empty_at_the_main_lane`); the count groups on the
    # enclosing sidechain's column instead.
    spawn["sidechain"] = {
        "agent_id": "ag_1",
        "agent_type": "explorer",
        "link": "resolved",
        "turns": [_tool_turn(0, "Read", {"file_path": "src/c.py"}, timestamp="2026-08-12T11:01:00Z")],
    }
    turns = [
        _tool_turn(0, "Read", {"file_path": "src/a.py"}, timestamp="2026-08-12T09:00:00Z"),
        _tool_turn(1, "Skill", {"skill": "wf-commit"}, timestamp="2026-08-12T10:00:00Z"),
        spawn,
    ]
    record = {
        "seq": seq,
        "segment_id": segment_id,
        "chunk_id": chunk_id,
        "node_id": node_id,
        "epoch": 1,
        "spawn_generation": 1,
        "turn_range_start": 0,
        "turn_range_end": len(turns) - 1,
        "final": True,
        "normalizer_version": "claude-code-jsonl/2",
        "harness_version": "claude-code-1.0",
        "harness_id": None,
        "model": None,
        "effort": None,
        "turns": turns,
    }
    resp = hub.client.post("/api/fleet/transcripts", json={"runner_id": "r1", "records": [record]})
    assert resp.status_code == 200, resp.text
    hub.resolve_hub(EventDerivationReconciler).sweep()


def _seeded_hub(tmp_path: Path) -> tuple[HubHarness, str]:
    """A routine-run chunk carrying a file_read/skill_invocation/agent_spawn triad and
    two usage facts on the same node — enough live data for every counts/spend route to
    return a non-empty row. The graph was minted twice under one name, a second chunk pinned
    to the remint carrying the same triad and a usage fact on the remint's own node, so
    `by_name=true` has two mints to fold on every counts/spend route."""
    hub = build_hub(tmp_path)
    chunk_id = _seed_chunk(hub)
    _push_transcript(hub, chunk_id=chunk_id, node_id=_NODE_ID)
    _push_usage(hub, chunk_id=chunk_id, node_id=_NODE_ID, epoch=1, seq=2, cost_usd=0.1)
    _push_usage(hub, chunk_id=chunk_id, node_id=_NODE_ID, epoch=1, seq=3, cost_usd=0.2)
    mint_graph(hub.engine, _REMINT_GRAPH_ID, name=_GRAPH_NAME, nodes={_REMINT_NODE_ID: "build"}, at=_NOW)
    remint_item = seed_work_item(
        hub_store_connections(hub.engine),
        graph_id=_REMINT_GRAPH_ID,
        author=WorkItemAuthor.user("u_1"),
        at=_NOW,
    )
    remint_chunk = f"ch_{remint_item.ref}"
    _push_transcript(hub, chunk_id=remint_chunk, node_id=_REMINT_NODE_ID, segment_id="sg_2", seq=4)
    _push_usage(hub, chunk_id=remint_chunk, node_id=_REMINT_NODE_ID, epoch=1, seq=5, cost_usd=0.4)
    return hub, chunk_id


def _fleet_path(chunk_id: str, suffix: str) -> str:
    return f"/api/fleet/chunks/{chunk_id}/analytics/{suffix}"


# --- 404s: unknown chunk, no run context -------------------------------------------


@pytest.mark.parametrize("suffix", _ROUTES)
def test_404s_on_an_unknown_chunk(tmp_path: Path, suffix: str) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get(_fleet_path("ch_ghost", suffix), params={"since": "2026-01-01T00:00:00Z"})
    assert resp.status_code == 404, resp.text
    assert "unknown chunk" in resp.json()["detail"]


@pytest.mark.parametrize("suffix", _ROUTES)
def test_404s_on_a_chunk_with_no_run_context(tmp_path: Path, suffix: str) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _seed_chunk(hub, with_run_context=False)
    resp = hub.client.get(_fleet_path(chunk_id, suffix), params={"since": "2026-01-01T00:00:00Z"})
    assert resp.status_code == 404, resp.text
    assert "no run context" in resp.json()["detail"]


# --- required window: since 422s unset, until alone is accepted --------------------


@pytest.mark.parametrize("suffix", _ROUTES)
def test_422s_without_since(tmp_path: Path, suffix: str) -> None:
    hub, chunk_id = _seeded_hub(tmp_path)
    resp = hub.client.get(_fleet_path(chunk_id, suffix))
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("suffix", _ROUTES)
def test_a_since_until_pair_is_accepted(tmp_path: Path, suffix: str) -> None:
    """`until` is optional alongside the required `since` — supplying both 200s. This
    proves nothing about `until` narrowing the query; that's the pair of tests below."""
    hub, chunk_id = _seeded_hub(tmp_path)
    resp = hub.client.get(
        _fleet_path(chunk_id, suffix), params={"since": "2020-01-01T00:00:00Z", "until": "2030-01-01T00:00:00Z"}
    )
    assert resp.status_code == 200, resp.text


# --- same rows as the matching operator route ---------------------------------------


@pytest.mark.parametrize("suffix", _ROUTES)
def test_same_rows_as_the_operator_route(tmp_path: Path, suffix: str) -> None:
    hub, chunk_id = _seeded_hub(tmp_path)
    params = {"since": "2020-01-01T00:00:00Z", "until": "2030-01-01T00:00:00Z"}

    fleet = hub.client.get(_fleet_path(chunk_id, suffix), params=params)
    operator = hub.client.get(_OPERATOR_PATH[suffix], params=params)

    assert fleet.status_code == 200, fleet.text
    assert operator.status_code == 200, operator.text
    assert fleet.json() == operator.json()
    key = "counts" if suffix.startswith("counts/") else "spend"
    assert fleet.json()[key] != []  # a window covering the seed proves the window reaches the query


def test_counts_files_limit_keeps_the_top_rows_with_their_full_counts(tmp_path: Path) -> None:
    hub, chunk_id = _seeded_hub(tmp_path)
    params = {"since": "2020-01-01T00:00:00Z"}
    path = _fleet_path(chunk_id, "counts/files")

    every = hub.client.get(path, params=params).json()["counts"]
    limited = hub.client.get(path, params={**params, "limit": 1})

    assert limited.status_code == 200, limited.text
    assert len(every) > 1
    assert limited.json()["counts"] == every[:1]
    assert limited.json() == hub.client.get(_OPERATOR_PATH["counts/files"], params={**params, "limit": 1}).json()
    assert hub.client.get(path, params={**params, "limit": 0}).status_code == 422


_BY_NAME_ROUTES = ["counts/nodes", "spend/nodes", "spend/graphs"]
_BY_NAME_WINDOW = {"since": "2020-01-01T00:00:00Z", "until": "2030-01-01T00:00:00Z"}


@pytest.mark.parametrize("suffix", _BY_NAME_ROUTES)
def test_by_name_rows_equal_the_operator_route(tmp_path: Path, suffix: str) -> None:
    hub, chunk_id = _seeded_hub(tmp_path)
    params = {**_BY_NAME_WINDOW, "by_name": "true"}

    fleet = hub.client.get(_fleet_path(chunk_id, suffix), params=params)
    operator = hub.client.get(_OPERATOR_PATH[suffix], params=params)
    unfolded = hub.client.get(_OPERATOR_PATH[suffix], params=_BY_NAME_WINDOW)

    assert fleet.status_code == 200, fleet.text
    assert fleet.json() == operator.json()
    key = "counts" if suffix.startswith("counts/") else "spend"
    assert len(unfolded.json()[key]) == 2  # two mints really exist, so the equal rows above are folded ones
    assert len(fleet.json()[key]) == 1


@pytest.mark.parametrize(
    ("suffix", "expected_key"), [("counts/nodes", "adv/build"), ("spend/nodes", "adv/build"), ("spend/graphs", "adv")]
)
def test_the_operator_route_folds_both_mints_into_one_named_row(tmp_path: Path, suffix: str, expected_key: str) -> None:
    hub, _chunk_id = _seeded_hub(tmp_path)

    resp = hub.client.get(_OPERATOR_PATH[suffix], params={**_BY_NAME_WINDOW, "by_name": "true"})

    assert resp.status_code == 200, resp.text
    if suffix.startswith("counts/"):
        [row] = resp.json()["counts"]
        unfolded = hub.client.get(_OPERATOR_PATH[suffix], params=_BY_NAME_WINDOW).json()["counts"]
        assert row["count"] == sum(r["count"] for r in unfolded)
        assert (row["graph_name"], row["node_name"]) == (_GRAPH_NAME, "build")
    else:
        [row] = resp.json()["spend"]
        assert row["input_tokens"] == 300
        assert row["cost_usd"] == pytest.approx(0.7)
    assert row["key"] == expected_key


@pytest.mark.parametrize("suffix", _ROUTES)
def test_a_window_excluding_the_seed_returns_no_rows(tmp_path: Path, suffix: str) -> None:
    """The window demonstrably reaches the query, not just the run-context gate."""
    hub, chunk_id = _seeded_hub(tmp_path)
    params = {"since": "2030-01-01T00:00:00Z"}

    fleet = hub.client.get(_fleet_path(chunk_id, suffix), params=params)
    operator = hub.client.get(_OPERATOR_PATH[suffix], params=params)

    assert fleet.status_code == 200, fleet.text
    key = "counts" if suffix.startswith("counts/") else "spend"
    assert fleet.json()[key] == []
    assert fleet.json() == operator.json()


@pytest.mark.parametrize("suffix", _COUNTS_ROUTES)
def test_until_narrows_the_window(tmp_path: Path, suffix: str) -> None:
    """`until` must reach the query, not just gate a 200: a
    window ending before the seed's later turns excludes the rows they alone produce,
    so deleting `until` from `AnalyticsWindow.scope` would turn this case red."""
    hub, chunk_id = _seeded_hub(tmp_path)
    since = {"since": "2020-01-01T00:00:00Z"}

    full = hub.client.get(_fleet_path(chunk_id, suffix), params=since)
    narrowed = hub.client.get(_fleet_path(chunk_id, suffix), params={**since, "until": "2026-08-12T09:30:00Z"})

    assert full.status_code == 200, full.text
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json() != full.json()


@pytest.mark.parametrize("suffix", _SPEND_ROUTES)
def test_until_narrows_the_window_for_spend(tmp_path: Path, suffix: str) -> None:
    """`until` narrows the spend rollups too: a window ending
    before the second usage fact's `recorded_at` excludes the cost it alone adds."""
    hub = build_hub(tmp_path)
    chunk_id = _seed_chunk(hub)
    node_id = "nd_build"
    _push_usage(hub, chunk_id=chunk_id, node_id=node_id, epoch=1, seq=1, cost_usd=0.1)
    hub.clock.advance(timedelta(days=1))
    cutoff = hub.clock.now().isoformat()
    _push_usage(hub, chunk_id=chunk_id, node_id=node_id, epoch=1, seq=2, cost_usd=0.2)
    since = {"since": "2020-01-01T00:00:00Z"}

    full = hub.client.get(_fleet_path(chunk_id, suffix), params=since)
    narrowed = hub.client.get(_fleet_path(chunk_id, suffix), params={**since, "until": cutoff})

    assert full.status_code == 200, full.text
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json() != full.json()


# --- no extra filter reaches the route ----------------------------------------------


@pytest.mark.parametrize("suffix", _ROUTES)
def test_takes_no_graph_or_source_filter(tmp_path: Path, suffix: str) -> None:
    """The route's own signature carries no such parameter — passing one is a no-op."""
    hub, chunk_id = _seeded_hub(tmp_path)
    params = {"since": "2020-01-01T00:00:00Z", "graph_id": "gr_other", "source": "other"}

    resp = hub.client.get(_fleet_path(chunk_id, suffix), params=params)

    assert resp.status_code == 200, resp.text
    key = "counts" if suffix.startswith("counts/") else "spend"
    assert resp.json()[key] != []
