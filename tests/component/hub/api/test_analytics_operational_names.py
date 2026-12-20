"""Names and the ``by_name`` roll-up on the duration and outcome routes (component tier): each
row names its graph and node over real SQL, two mints of one graph fold into one row whose
measures are the sums, an id that no longer resolves keeps its own row with null names, the
name lookup's statement count stays flat as the ids grow within a batch, and it reads only
the caller's tenant."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.analytics_durations_world import complete_node, mint_chunk, seeded_hub
from tests.support.hub_request_auth import cookie
from tests.support.scaffolding import (
    HubHarness,
    add_tenant,
    count_queries,
    default_tenant,
    mint_graph,
    report_lease,
    scoped_connections,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Role
from winter_fleet.hub.domain.observability.analytics.operational import IReadOperationalAnalytics, OperationalCriteria
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.internal.analytics_operational_store import graph_names_stmt
from winter_fleet.hub.store.internal.node_names import node_names_stmt

#: The same graph name as the seeded one, with a changed prompt, so posting it mints a second version.
_REMINT_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: Build it again.
    judgement:
      prompt: Assess the build.
      choices:
        pass:
          description: Complete.
          to: review
        fail:
          description: Incomplete.
          to: build
  review:
    executor: runner
    prompt: Review it.
    judgement:
      prompt: Assess the review.
      choices:
        pass:
          description: Complete.
          to: done
"""


def _remint(hub: HubHarness, token: str) -> tuple[str, dict[str, str]]:
    graph = hub.client.post("/api/graphs", json={"definition_yaml": _REMINT_YAML}, headers=cookie(token))
    assert graph.status_code == 201, graph.text
    return graph.json()["graph_id"], {n["name"]: n["node_id"] for n in graph.json()["nodes"]}


def _two_mints(tmp_path: Path) -> tuple[HubHarness, str, list[str], list[dict[str, str]]]:
    """Two versions of one graph, each with a chunk run through ``build``: the first takes
    one 10s step, the second one 10s failed step and one 80s step — uneven step counts, so
    the fold's average (100/3) differs from the mean of the two rows' averages (25)."""
    hub, token, graph_id, nodes = seeded_hub(tmp_path)
    first = mint_chunk(hub, token, ref="1")
    report_lease(hub, first, epoch=1, seq=1)
    hub.clock.advance(timedelta(seconds=10))
    complete_node(hub, first, epoch=1, from_node_id=nodes["build"], choice="pass")

    admin_token = seed_session(hub, seed_user(hub, username="admin2", role=Role.ADMIN))
    remint_id, remint_nodes = _remint(hub, admin_token)
    second = mint_chunk(hub, token, ref="2")
    report_lease(hub, second, epoch=1, seq=2)
    hub.clock.advance(timedelta(seconds=10))
    complete_node(hub, second, epoch=1, from_node_id=remint_nodes["build"], choice="fail")
    report_lease(hub, second, epoch=2, seq=3)
    hub.clock.advance(timedelta(seconds=80))
    complete_node(hub, second, epoch=2, from_node_id=remint_nodes["build"], choice="pass")
    return hub, token, [graph_id, remint_id], [nodes, remint_nodes]


def test_duration_and_outcome_rows_name_their_graph_and_node(tmp_path: Path) -> None:
    hub, token, graph_ids, nodes = _two_mints(tmp_path)

    by_node = hub.client.get("/api/analytics/durations/nodes", headers=cookie(token)).json()["durations"]
    by_graph = hub.client.get("/api/analytics/durations/graphs", headers=cookie(token)).json()["durations"]
    outcomes = hub.client.get("/api/analytics/outcomes/nodes", headers=cookie(token)).json()["outcomes"]

    assert sorted(r["key"] for r in by_node) == sorted(n["build"] for n in nodes)
    assert {(r["graph_name"], r["node_name"]) for r in by_node} == {("default-delivery", "build")}
    assert sorted(r["key"] for r in by_graph) == sorted(graph_ids)
    assert {(r["graph_name"], r["node_name"]) for r in by_graph} == {("default-delivery", None)}
    assert sorted(r["node_id"] for r in outcomes) == sorted(n["build"] for n in nodes)
    assert {(r["graph_name"], r["node_name"]) for r in outcomes} == {("default-delivery", "build")}


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("/api/analytics/durations/nodes", "default-delivery/build"),
        ("/api/analytics/durations/graphs", "default-delivery"),
    ],
)
def test_by_name_folds_two_mints_into_one_duration_row_averaged_over_every_step(
    tmp_path: Path, path: str, key: str
) -> None:
    hub, token, _graph_ids, _nodes = _two_mints(tmp_path)

    resp = hub.client.get(path, params={"by_name": "true"}, headers=cookie(token))

    assert resp.status_code == 200, resp.text
    [row] = resp.json()["durations"]
    assert (row["key"], row["completed_steps"], row["total_seconds"]) == (key, 3, 100.0)
    assert row["avg_seconds"] == pytest.approx(100.0 / 3)


def test_by_name_folds_two_mints_into_one_outcome_row_holding_the_sums(tmp_path: Path) -> None:
    hub, token, _graph_ids, _nodes = _two_mints(tmp_path)

    resp = hub.client.get("/api/analytics/outcomes/nodes", params={"by_name": "true"}, headers=cookie(token))

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcomes"] == [
        {
            "node_id": "default-delivery/build",
            "choice_counts": {"pass": 2, "fail": 1},
            "attempt_failures": 0,
            "graph_name": "default-delivery",
            "node_name": "build",
        }
    ]


def test_an_id_that_no_longer_resolves_keeps_its_own_row_with_null_names(tmp_path: Path) -> None:
    hub, token, _graph_ids, nodes = _two_mints(tmp_path)
    gone = nodes[0]["build"]
    with hub.engine.begin() as conn:
        conn.execute(
            sa.delete(schema.graph_nodes).where(
                schema.graph_nodes.c.tenant_id == default_tenant(hub.engine), schema.graph_nodes.c.node_id == gone
            )
        )

    folded = hub.client.get("/api/analytics/outcomes/nodes", params={"by_name": "true"}, headers=cookie(token)).json()[
        "outcomes"
    ]

    assert [(r["node_id"], r["choice_counts"], r["graph_name"], r["node_name"]) for r in folded] == [
        ("default-delivery/build", {"fail": 1, "pass": 1}, "default-delivery", "build"),
        (gone, {"pass": 1}, None, None),
    ]


def test_the_name_lookup_is_flat_as_the_ids_grow_within_a_batch(tmp_path: Path) -> None:
    hub, token, _graph_id, nodes = seeded_hub(tmp_path)
    operational = hub.default_adapter(IReadOperationalAnalytics)
    chunk_id = mint_chunk(hub, token)
    report_lease(hub, chunk_id, epoch=1, seq=1)
    hub.clock.advance(timedelta(seconds=5))
    complete_node(hub, chunk_id, epoch=1, from_node_id=nodes["build"], choice="pass")
    one_id = count_queries(hub.engine, lambda: operational.durations_by_node(OperationalCriteria()))

    report_lease(hub, chunk_id, epoch=2, seq=2)
    hub.clock.advance(timedelta(seconds=5))
    complete_node(hub, chunk_id, epoch=2, from_node_id=nodes["review"], choice="pass")

    assert len(operational.durations_by_node(OperationalCriteria())) == 2
    assert count_queries(hub.engine, lambda: operational.durations_by_node(OperationalCriteria())) == one_id


def test_the_name_lookup_reads_only_the_callers_tenant(tmp_path: Path) -> None:
    hub, _token, graph_id, nodes = seeded_hub(tmp_path)
    home = scoped_connections(hub.engine, default_tenant(hub.engine))
    other = add_tenant(hub.engine, "other")
    at = datetime(2026, 1, 1, tzinfo=UTC)
    mint_graph(hub.engine, "gr_other", name="default-delivery", nodes={"nd_other": "build"}, at=at, tenant=other)

    with home.read("names") as conn:
        home_nodes = conn.execute(node_names_stmt(home, [nodes["build"], "nd_other"])).all()
        home_graphs = conn.execute(graph_names_stmt(home, [graph_id, "gr_other"])).all()

    assert [r.node_id for r in home_nodes] == [nodes["build"]]
    assert [r.graph_id for r in home_graphs] == [graph_id]
