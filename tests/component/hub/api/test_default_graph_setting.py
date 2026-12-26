"""The tenant's ``default_graph`` setting over a tenant-scoped hub: the settings API shows, sets and returns it to
``default``; a new tenant ingests onto the packaged triage graph named ``default``; a tenant on ``default-delivery``
ingests onto that graph, customized, untouched; chunk ingest, a work source's new item and an accepted garden proposal
each land on the graph the setting names; a name no graph has had mints the packaged triage graph once under it, even
when two ingests race; a retired default refuses naming the setting; and a graph sync reconciles the triage graph under
the configured name, minting no second default."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_project,
    default_tenant,
    hub_scoped,
    hub_store_connections,
    stamp,
)
from winter_fleet.foundation.garden_proposals import GardenProposalOrigin
from winter_fleet.hub.api.default_graph import TenantDefaultGraph
from winter_fleet.hub.domain.graph.lifecycle import GraphLifecycleService
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.graph_sync import GraphReconciliation, GraphSyncStatus
from winter_fleet.hub.graphs import PACKAGED
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.hub.store.internal.garden_proposal_store import GardenProposalStore

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)

_CUSTOM = """
name: default-delivery
entry: build
nodes:
  build:
    prompt: Build it, the customized way.
    judgement:
      prompt: Did it build?
      choices:
        success: {description: Built., to: done}
"""


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path)


def _set(hub: HubHarness, value: str | None) -> dict[str, Any]:
    resp = hub.client.patch("/api/settings", json={"default_graph": value})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _ingest(hub: HubHarness, ref: str) -> str:
    resp = hub.client.post("/api/chunks", json={"tokens": [f"default:{ref}"]})
    assert resp.status_code == 201, resp.text
    return resp.json()["chunk_id"]


def _graph_of(hub: HubHarness, chunk_id: str) -> Graph:
    graph_id = hub.client.get(f"/api/chunks/{chunk_id}").json()["graph_id"]
    graph = hub.default_adapter(IReadGraphRepository).get(graph_id)
    assert graph is not None
    return graph


def _named(hub: HubHarness, name: str) -> list[str]:
    return [g.graph_id for g in hub.default_adapter(IReadGraphRepository).list_summaries() if g.name == name]


def _mint(hub: HubHarness, definition: str) -> str:
    resp = hub.client.post("/api/graphs", json={"definition_yaml": definition})
    assert resp.status_code == 201, resp.text
    return resp.json()["graph_id"]


def test_the_settings_show_set_and_return_default_graph_to_default(hub: HubHarness) -> None:
    assert hub.client.get("/api/settings").json()["default_graph"] == "default"

    edited = _set(hub, "triage-lane")
    assert (edited["default_graph"], edited["revision"]) == ("triage-lane", 2)
    assert _set(hub, "triage-lane")["revision"] == 2  # a no-op keeps the revision

    returned = _set(hub, None)
    assert (returned["default_graph"], returned["revision"]) == ("default", 3)
    changes = hub.client.get("/api/config/changes", params={"record_kind": "tenant_settings"}).json()["changes"]
    assert [(d["old"], d["new"]) for c in changes for d in c["diff"] if d["field"] == "default_graph"] == [
        ("triage-lane", "default"),
        ("default", "triage-lane"),
    ]


@pytest.mark.parametrize("name", ["", "two words", "graph:other"])
def test_a_default_graph_that_is_not_a_graph_name_is_refused(hub: HubHarness, name: str) -> None:
    resp = hub.client.patch("/api/settings", json={"default_graph": name})

    assert resp.status_code == 422, resp.text
    assert hub.client.get("/api/settings").json()["revision"] == 1


def test_a_new_tenant_ingests_onto_the_packaged_triage_graph_named_default(hub: HubHarness) -> None:
    graph = _graph_of(hub, _ingest(hub, "1"))

    assert graph.name == "default"
    assert PACKAGED.default.doc.name == "default"
    assert graph.entry_node_id.endswith("triage") or any(n.name == "triage" for n in graph.nodes)


def test_a_new_tenant_holds_the_triage_graph_named_default_from_its_creation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    acme = hub.add_tenant("acme")

    resp = acme.client.post("/api/work-sources/hub/items", json={"title": "t", "body": "b"})

    assert resp.status_code == 201, resp.text
    graph_id = acme.client.get(f"/api/chunks/{resp.json()['chunk_id']}").json()["graph_id"]
    graph = acme.default_adapter(IReadGraphRepository).get(graph_id)
    assert graph is not None and graph.name == "default"
    assert acme.client.get("/api/settings").json()["default_graph"] == "default"
    names = {g.name for g in acme.default_adapter(IReadGraphRepository).list_summaries()}
    assert "default" in names and "default-delivery" not in names


def test_an_upgraded_tenant_ingests_onto_its_customized_default_delivery_graph(hub: HubHarness) -> None:
    """The upgrade sets ``default_graph`` to ``default-delivery`` for a tenant that minted one; set here as the
    revision leaves it, with no settings write."""
    custom = _mint(hub, _CUSTOM)
    with hub.engine.begin() as conn:
        conn.execute(hub_scoped(sa.update(s.tenant_settings).values(default_graph="default-delivery")))

    graph = _graph_of(hub, _ingest(hub, "1"))

    assert graph.graph_id == custom
    assert _named(hub, "default") == []
    assert hub.client.get("/api/settings").json()["default_graph"] == "default-delivery"


def test_chunk_ingest_lands_on_the_named_graph_and_a_change_moves_no_chunk(hub: HubHarness) -> None:
    before = _ingest(hub, "1")
    other = _mint(hub, _CUSTOM.replace("default-delivery", "other-lane"))

    _set(hub, "other-lane")
    after = _ingest(hub, "2")

    assert _graph_of(hub, before).name == "default"
    assert _graph_of(hub, after).graph_id == other


def test_a_work_source_item_lands_on_the_named_graph(hub: HubHarness) -> None:
    other = _mint(hub, _CUSTOM.replace("default-delivery", "other-lane"))
    _set(hub, "other-lane")

    created = hub.client.post("/api/work-sources/hub/items", json={"title": "t", "body": "b"})

    assert created.status_code == 201, created.text
    assert _graph_of(hub, created.json()["chunk_id"]).graph_id == other


def _seed_proposal(hub: HubHarness) -> None:
    with hub.engine.begin() as conn:
        conn.execute(s.scopes.insert().values(stamp(s.scopes, slug="blizzard", description="", created_at=_NOW)))
    FindingStore(hub_store_connections(hub.engine)).add(
        "fin_1",
        project_id=default_project(hub.engine),
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    GardenProposalStore(hub_store_connections(hub.engine)).create(
        "gprop_1",
        project_id=default_project(hub.engine),
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="fix-the-source",
        title="Author a docstring standard",
        body="the case",
        findings=["fin_1"],
        at=_NOW,
    )


def test_an_accepted_garden_proposal_lands_on_the_named_graph(hub: HubHarness) -> None:
    _seed_proposal(hub)
    other = _mint(hub, _CUSTOM.replace("default-delivery", "other-lane"))
    _set(hub, "other-lane")

    resp = hub.client.post("/api/garden-proposals/gprop_1/accept", json={"mint_work_item": True})

    assert resp.status_code == 200, resp.text
    chunks = hub.client.get("/api/chunks").json()["chunks"]
    assert [c["graph_id"] for c in chunks] == [other]


def test_a_name_no_graph_has_had_mints_the_triage_graph_under_it_on_the_next_ingest(hub: HubHarness) -> None:
    _set(hub, "front-door")
    assert _named(hub, "front-door") == []

    first = _graph_of(hub, _ingest(hub, "1"))
    second = _graph_of(hub, _ingest(hub, "2"))

    assert first.name == "front-door" and first.graph_id == second.graph_id
    assert _named(hub, "front-door") == [first.graph_id]
    assert {n.name for n in first.nodes} == {n.name for n in PACKAGED.default.doc.nodes}


def test_two_racing_ingests_onto_a_new_name_mint_it_once(hub: HubHarness) -> None:
    """The first resolution is held inside its locked mint; the second, keyed on the configured name, waits on the
    lock and then finds the first's graph rather than minting its own."""
    _set(hub, "front-door")
    store: Any = hub.default_adapter(IReadGraphRepository)
    real_mint = store.mint
    entered, release = threading.Event(), threading.Event()

    def _blocking_mint(
        graph: Graph, *, definition_yaml: str, at: datetime, transaction: Transaction | None = None
    ) -> None:
        entered.set()
        assert release.wait(timeout=60), "test never released the first mint"
        real_mint(graph, definition_yaml=definition_yaml, at=at, transaction=transaction)

    store.mint = _blocking_mint
    ids: dict[str, str] = {}
    errors: dict[str, BaseException] = {}

    def _ensure(name: str) -> None:
        try:
            ids[name] = hub.default_adapter(TenantDefaultGraph).ensure().graph_id
        except BaseException as error:
            errors[name] = error

    first = threading.Thread(target=_ensure, args=("first",))
    first.start()
    assert entered.wait(timeout=60), "first resolution never reached its locked mint"
    second = threading.Thread(target=_ensure, args=("second",))
    second.start()
    second.join(timeout=0.3)
    assert second.is_alive(), "the second resolution completed while the first held the name lock"
    release.set()
    first.join(timeout=60)
    second.join(timeout=60)
    store.mint = real_mint
    for name, error in errors.items():
        raise AssertionError(f"the {name} resolution raised") from error

    assert ids["first"] == ids["second"]
    assert _named(hub, "front-door") == [ids["first"]]


def test_ingest_onto_a_retired_default_graph_is_refused_naming_the_setting(hub: HubHarness) -> None:
    graph = _graph_of(hub, _ingest(hub, "1"))
    hub.resolve(default_tenant(hub.engine), GraphLifecycleService).retire(graph, by="operator")

    resp = hub.client.post("/api/chunks", json={"tokens": ["default:2"]})

    assert resp.status_code == 503, resp.text
    assert resp.json()["type"] == "urn:blizzard:problem:default-graph-retired"
    assert "'default'" in resp.json()["detail"] and "default_graph" in resp.json()["detail"]


def test_graph_sync_reconciles_the_triage_graph_under_the_configured_name(hub: HubHarness) -> None:
    """A tenant on ``default-delivery`` that holds the packaged triage graph under that name: a sync finds it up to
    date and mints no graph named ``default`` beside it."""
    _set(hub, "default-delivery")
    held = _graph_of(hub, _ingest(hub, "1"))
    assert held.name == "default-delivery"

    outcomes = {o.name: o.status for o in hub.default_adapter(GraphReconciliation).outcomes()}

    assert outcomes["default-delivery"] == GraphSyncStatus.UP_TO_DATE
    assert "default" not in outcomes
    assert _named(hub, "default") == []
    assert _named(hub, "default-delivery") == [held.graph_id]


def test_graph_sync_through_the_admin_route_mints_no_second_default(hub: HubHarness) -> None:
    _set(hub, "front-door")

    resp = hub.client.post("/api/admin/graphs/sync", json={})

    assert resp.status_code == 200, resp.text
    assert len(_named(hub, "front-door")) == 1
    assert _named(hub, "default") == []


def test_a_sync_after_the_setting_changes_reconciles_under_the_new_name(hub: HubHarness) -> None:
    """One process: the first sync builds the tenant's reconciliation, and a later one reads the setting afresh."""
    _set(hub, "first-door")
    assert hub.client.post("/api/admin/graphs/sync", json={}).status_code == 200
    held = _named(hub, "first-door")

    _set(hub, "second-door")
    assert hub.client.post("/api/admin/graphs/sync", json={}).status_code == 200

    assert len(_named(hub, "second-door")) == 1
    assert _named(hub, "first-door") == held


@pytest.mark.parametrize("lane", [f.doc.name for f in PACKAGED.files if f.path != PACKAGED.default.path])
def test_a_sync_leaves_a_packaged_lane_the_setting_names_as_packaged(hub: HubHarness, lane: str) -> None:
    _set(hub, lane)

    first = hub.default_adapter(GraphReconciliation).outcomes()
    second = hub.default_adapter(GraphReconciliation).outcomes()

    assert [o.name for o in first].count(lane) == 1
    assert {o.status for o in first} == {GraphSyncStatus.MINTED}
    assert {o.status for o in second} == {GraphSyncStatus.UP_TO_DATE}
    packaged = next(f.doc for f in PACKAGED.files if f.doc.name == lane)
    assert {n.name for n in _graph_of(hub, _ingest(hub, "1")).nodes} == {n.name for n in packaged.nodes}


def _apply(hub: HubHarness, settings: dict[str, object]) -> Any:
    return hub.client.post("/api/config/apply", json={"version": 3, "settings": settings})


def test_a_configuration_document_sets_exports_and_returns_default_graph(hub: HubHarness) -> None:
    applied = _apply(hub, {"default_graph": "front-door"})
    assert applied.status_code == 200, applied.text
    assert [(o["kind"], o["op"]) for o in applied.json()["outcomes"]] == [("tenant_settings", "edit")]
    assert hub.client.get("/api/settings").json()["default_graph"] == "front-door"

    full = hub.client.get("/api/config/export/complete").json()
    assert full["settings"] == {"default_urgency": "standard", "default_graph": "front-door"}
    for released in ("/api/config/export/full", "/api/config/export"):
        assert hub.client.get(released).json()["settings"] == {"default_urgency": "standard"}
    replay = hub.client.post("/api/config/apply", json=full)
    assert [o["op"] for o in replay.json()["outcomes"] if o["kind"] == "tenant_settings"] == ["unchanged"]

    assert _apply(hub, {"default_graph": None}).status_code == 200
    assert hub.client.get("/api/settings").json()["default_graph"] == "default"


def test_a_document_naming_both_settings_writes_one_change(hub: HubHarness) -> None:
    assert hub.client.post("/api/urgencies", json={"slug": "urgent"}).status_code == 201

    applied = _apply(hub, {"default_urgency": "urgent", "default_graph": "front-door"})

    assert applied.status_code == 200, applied.text
    (outcome,) = [o for o in applied.json()["outcomes"] if o["kind"] == "tenant_settings"]
    assert sorted(d["field"] for d in outcome["diff"]) == ["default_graph", "default_urgency"]
    assert hub.client.get("/api/settings").json()["revision"] == 2


def test_a_document_naming_a_malformed_default_graph_is_refused(hub: HubHarness) -> None:
    applied = _apply(hub, {"default_graph": "two words"})

    assert applied.status_code == 422, applied.text
    assert hub.client.get("/api/settings").json()["default_graph"] == "default"
