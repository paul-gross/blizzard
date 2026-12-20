"""Garden-proposal refusals at the routes (component tier): a closed proposal answers
409 ahead of every other refusal, an accept minting nothing takes no body, an accept's
blank reason is stored as none, and attach/detach must name a finding."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.packaged_graphs import packaged_default_yaml
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_project,
    default_tenant,
    hub_store_connections,
    stamp,
)
from winter_fleet.foundation.garden_proposals import GardenProposalOrigin
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.domain.graph.lifecycle import GraphLifecycleService
from winter_fleet.hub.graphs import PACKAGED as PACKAGED_GRAPHS
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.hub.store.internal.garden_proposal_store import GardenProposalStore

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _seed(hub: HubHarness) -> None:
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


def test_passing_a_closed_proposal_with_a_blank_reason_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)
    hub.client.post("/api/garden-proposals/gprop_1/pass", json={"reason": "not worth it"})

    resp = hub.client.post("/api/garden-proposals/gprop_1/pass", json={"reason": "   "})

    assert resp.status_code == 409, resp.text


def test_accepting_without_minting_but_with_a_body_is_422_and_closes_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)

    resp = hub.client.post(
        "/api/garden-proposals/gprop_1/accept", json={"mint_work_item": False, "body": "never lands"}
    )

    assert resp.status_code == 422, resp.text
    assert hub.client.get("/api/garden-proposals/gprop_1").json()["closure"] is None


def test_a_body_without_mint_on_a_closed_proposal_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)
    hub.client.post("/api/garden-proposals/gprop_1/pass", json={"reason": "not worth it"})

    resp = hub.client.post("/api/garden-proposals/gprop_1/accept", json={"mint_work_item": False, "body": "b"})

    assert resp.status_code == 409, resp.text


@pytest.mark.parametrize("mint", [True, False])
@pytest.mark.parametrize("urgency", ["unknown", "retired"])
def test_an_accept_stating_a_bad_urgency_on_a_closed_proposal_is_409(tmp_path: Path, mint: bool, urgency: str) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)
    if urgency == "retired":
        assert hub.client.post("/api/urgencies", json={"slug": "retired"}).status_code == 201
        assert hub.client.post("/api/urgencies/retired/retire", json={}).status_code == 200
    hub.client.post("/api/garden-proposals/gprop_1/pass", json={"reason": "not worth it"})

    resp = hub.client.post("/api/garden-proposals/gprop_1/accept", json={"mint_work_item": mint, "urgency": urgency})

    assert resp.status_code == 409, resp.text


def test_an_open_minting_accept_stating_an_unknown_urgency_is_422_and_closes_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)

    resp = hub.client.post("/api/garden-proposals/gprop_1/accept", json={"mint_work_item": True, "urgency": "nope"})

    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == "no urgency nope"
    assert hub.client.get("/api/garden-proposals/gprop_1").json()["closure"] is None


@pytest.mark.parametrize("mint", [False, True])
def test_an_accepts_blank_reason_is_stored_as_none(tmp_path: Path, mint: bool) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)

    resp = hub.client.post("/api/garden-proposals/gprop_1/accept", json={"mint_work_item": mint, "reason": "   "})

    assert resp.status_code == 200, resp.text
    assert resp.json()["closure"]["reason"] is None


def test_an_accepts_reason_is_stored_stripped(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)

    resp = hub.client.post(
        "/api/garden-proposals/gprop_1/accept", json={"mint_work_item": False, "reason": "  by hand "}
    )

    assert resp.json()["closure"]["reason"] == "by hand"


@pytest.mark.parametrize("verb", ["attach", "detach"])
def test_attach_or_detach_naming_no_finding_is_422(tmp_path: Path, verb: str) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)

    resp = hub.client.post(f"/api/garden-proposals/gprop_1/{verb}", json={"findings": []})

    assert resp.status_code == 422, resp.text
    assert hub.client.get("/api/garden-proposals/gprop_1").json()["findings"] == ["fin_1"]


@pytest.mark.parametrize("verb", ["attach", "detach"])
def test_attach_or_detach_naming_no_finding_on_a_closed_proposal_is_409(tmp_path: Path, verb: str) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)
    hub.client.post("/api/garden-proposals/gprop_1/pass", json={"reason": "not worth it"})

    resp = hub.client.post(f"/api/garden-proposals/gprop_1/{verb}", json={"findings": []})

    assert resp.status_code == 409, resp.text


def test_accepting_with_the_default_graph_retired_is_503_and_closes_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed(hub)
    graph = hub.default_adapter(DefaultGraphService).ensure_default(
        PACKAGED_GRAPHS.default.doc, definition_yaml=packaged_default_yaml()
    )
    hub.resolve(default_tenant(hub.engine), GraphLifecycleService).retire(graph, by="operator")

    resp = hub.client.post("/api/garden-proposals/gprop_1/accept", json={"mint_work_item": True})

    assert resp.status_code == 503, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["type"] == "urn:blizzard:problem:default-graph-retired"
    assert resp.json()["title"] == "Default graph retired"
    assert PACKAGED_GRAPHS.default.doc.name in resp.json()["detail"]
    assert hub.client.get("/api/garden-proposals/gprop_1").json()["closure"] is None
