"""The SHIPPED ``advanced-development-workflow`` graph's ``deliver`` node routes each answer
its ``land`` action gives against the in-memory GitHub double — component tier.

Mints the real, packaged graph, seeding the chunk directly at ``deliver``'s minted node
id via a direct transition-fact insert.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from tests.support.delivery_conflict_world import (
    _COMMIT,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.delivery_conflict_world
    github_double,
    mint_and_claim,
    seed_at_deliver_with_an_unlanded_commit,
)
from tests.support.github_double import RED, change
from tests.support.scaffolding import (
    DEFAULT_FIXTURE_REPOSITORIES,
    HubHarness,
    build_hub,
    chunk_facts_of,
    chunk_stores,
    chunk_unit,
    hub_store_connections,
    report_lease,
)
from winter_fleet.hub.config_defaults import DEFAULT_NODE_BOUNCE_CAP
from winter_fleet.hub.domain.chunk.model import WorkRef, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository, IWriteChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.events import IReadChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.forge.landing import Mergeability


def test_a_dirty_conflict_routes_to_resolve_and_records_a_bounce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, forges=github_double(mergeability=Mergeability.CONFLICTING).forges)
    chunk_id, nodes = mint_and_claim(hub)
    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes)
    report_lease(hub, chunk_id, epoch=1, seq=1)

    assert hub.turn_outcome(chunk_id) == "conflict"

    # The accepted transition's target node is `resolve` — the named assertion a
    # mutation proof (deleting the choice from graph.yaml) must break.
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["current_node_id"] == nodes["resolve"]
    assert detail["current_node_name"] == "resolve"

    assert len(detail["bounces"]) == 1
    assert detail["bounces"][0]["cause"] == "conflict"
    bounce_assets = [a for a in detail["artifacts"] if a["name"] == "bounce-envelope"]
    assert len(bounce_assets) == 1, detail["artifacts"]
    assert detail["landed"] is False

    # The negative that is the whole point of this test: no unroutable-outcome
    # artifact, no unroutable-outcome event.
    unroutable_artifacts = [a for a in detail["artifacts"] if a["name"] == "hub-unroutable-outcome"]
    assert unroutable_artifacts == []
    unroutable_events = [
        e
        for e in hub.default_adapter(IReadChunkEventsRepository).list_events(chunk_id=chunk_id)
        if e.kind == "hub-node-unroutable-outcome"
    ]
    assert unroutable_events == []


def _cross_the_bounce_cap(hub: HubHarness, chunk_id: str, nodes: dict[str, str], cap: int) -> None:
    """Pre-seed ``cap`` prior bounces (idempotent per ``(chunk_id, epoch)``) at ``deliver``, which authors no
    ``bounce_cap``, then answer its next turn with a conflict: an escalation iff the cap in force is ``cap``."""
    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes)
    stores = chunk_stores(hub.engine, hub.clock)
    for epoch in range(1, cap + 1):
        with chunk_unit(hub_store_connections(hub.engine), chunk_id) as tx:
            stores.escalations.record_bounce(
                chunk_id,
                epoch=epoch,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=False,
                cause="conflict",
                envelope="{}",
                at=hub.clock.now(),
                transaction=tx,
            )
    report_lease(hub, chunk_id, epoch=cap + 1, seq=1)

    assert hub.turn_outcome(chunk_id) == "escalated"

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "needs_human"
    assert len(detail["bounces"]) == cap + 1
    assert detail["escalation"]["cause"] == "bounce-cap"
    assert detail["escalation"]["takeover_command"] == ""
    assert detail["escalation"]["detail"] == f"bounce cap ({cap}) crossed after {cap + 1} bounces"
    # The escalation holds the route: the runner's tenure outlives it, so a requeue resumes in place.
    assert chunk_facts_of(hub, chunk_id).routes.newest is not None


def test_a_dirty_conflict_escalates_once_the_bounce_cap_is_crossed(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, forges=github_double(mergeability=Mergeability.CONFLICTING).forges)
    chunk_id, nodes = mint_and_claim(hub)

    _cross_the_bounce_cap(hub, chunk_id, nodes, DEFAULT_NODE_BOUNCE_CAP)


def test_a_graph_minted_before_the_bounce_cap_default_moves_runs_with_the_moved_default(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, forges=github_double(mergeability=Mergeability.CONFLICTING).forges, with_settings=True)
    chunk_id, nodes = mint_and_claim(hub)

    edit = hub.client.patch(
        "/api/admin/settings", headers={"If-Match": "0"}, json={"set": {"node_defaults.bounce_cap": 2}}
    )
    assert edit.status_code == 200, edit.text

    _cross_the_bounce_cap(hub, chunk_id, nodes, 2)


def test_a_graph_minted_before_the_ci_reruns_default_moves_runs_with_the_moved_default(tmp_path: Path) -> None:
    double = github_double(checks={_COMMIT: RED, "main": RED})
    hub = build_hub(tmp_path, forges=double.forges, with_settings=True)
    chunk_id, nodes = mint_and_claim(hub)

    edit = hub.client.patch(
        "/api/admin/settings", headers={"If-Match": "0"}, json={"set": {"node_defaults.ci_reruns": 0}}
    )
    assert edit.status_code == 200, edit.text

    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes)
    report_lease(hub, chunk_id, epoch=1, seq=1)
    assert hub.turn_outcome(chunk_id) == "inherited-failure"
    assert double.named("rerun_check") == []


def _envelope(hub: HubHarness, chunk_id: str) -> dict[str, Any]:
    (bounce,) = hub.client.get(f"/api/chunks/{chunk_id}").json()["bounces"]
    return json.loads(bounce["envelope"])


def test_a_red_check_envelope_names_the_unlanded_repo_its_pr_and_the_land_action(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, forges=github_double(checks={_COMMIT: RED}).forges)
    chunk_id, nodes = mint_and_claim(hub)
    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes)
    report_lease(hub, chunk_id, epoch=1, seq=1)
    assert hub.turn_outcome(chunk_id) == "failure"
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["current_node_name"] == "resolve"

    envelope = _envelope(hub, chunk_id)
    assert [u["repo"] for u in envelope["unlanded"]] == ["acme/widget"]
    assert envelope["unlanded"][0]["branch"] == "feat/thing"
    assert envelope["unlanded"][0]["commit"] == _COMMIT
    assert envelope["unlanded"][0]["pr"] == {"number": 1, "url": "https://github.example/acme/widget/pull/1"}
    assert "step" not in envelope
    assert envelope["action"] == {"name": "land", "choice": "failure", "log_artifact": "hub-log.land"}
    assert envelope["detail"] == ""
    assert envelope["diagnostic"] is None
    artifact_names = {a["name"] for a in hub.client.get(f"/api/chunks/{chunk_id}").json()["artifacts"]}
    assert "hub-log.land" in artifact_names


def test_an_envelope_lists_only_the_unlanded_repo_with_its_pr(tmp_path: Path) -> None:
    pr = replace(
        change("acme/widget", 945, branch="feat/thing", sha=_COMMIT, base="main"),
        web_url="https://x/acme/widget/pull/945",
    )
    double = github_double("acme/done", "acme/widget", mergeability=Mergeability.CONFLICTING)
    double.repos["acme/widget"].changes[945] = pr
    repositories = [replace(DEFAULT_FIXTURE_REPOSITORIES[0], repo=name) for name in ("widget", "done")]
    hub = build_hub(tmp_path, forges=double.forges, repositories=repositories)
    chunk_id, nodes = mint_and_claim(hub)
    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes, repos=("acme/done", "acme/widget"))
    _record(hub, chunk_id, nodes, "merged/acme/done", "d" * 40)
    report_lease(hub, chunk_id, epoch=1, seq=1)
    hub.take_turns()

    envelope = _envelope(hub, chunk_id)
    assert [u["repo"] for u in envelope["unlanded"]] == ["acme/widget"]
    assert envelope["unlanded"][0]["pr"] == {"number": 945, "url": "https://x/acme/widget/pull/945"}
    assert "did not land" not in envelope["detail"]
    assert envelope["diagnostic"] is None
    assert [repo for repo, _ in double.named("open_change")] == []


def test_a_conflict_answered_by_the_action_names_no_step_in_its_envelope(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, forges=github_double(mergeability=Mergeability.CONFLICTING).forges)
    chunk_id, nodes = mint_and_claim(hub)
    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes)
    report_lease(hub, chunk_id, epoch=1, seq=1)
    hub.take_turns()

    envelope = _envelope(hub, chunk_id)
    assert "step" not in envelope
    assert envelope["action"]["choice"] == "conflict"
    assert envelope["cause"] == "conflict" and envelope["diagnostic"] is None
    assert [u["repo"] for u in envelope["unlanded"]] == ["acme/widget"]
    assert "exited" not in envelope["detail"]


def test_a_blank_landing_marker_leaves_its_repo_unlanded_in_the_envelope(tmp_path: Path) -> None:
    repositories = [replace(DEFAULT_FIXTURE_REPOSITORIES[0], repo=name) for name in ("widget", "gadget")]
    double = github_double("acme/widget", "acme/gadget", mergeability=Mergeability.CONFLICTING)
    hub = build_hub(tmp_path, forges=double.forges, repositories=repositories)
    chunk_id, nodes = mint_and_claim(hub)
    seed_at_deliver_with_an_unlanded_commit(hub, chunk_id, nodes, repos=("acme/widget", "acme/gadget"))
    _record(hub, chunk_id, nodes, "merged/acme/widget", "  ")
    report_lease(hub, chunk_id, epoch=1, seq=1)
    hub.take_turns()

    assert sorted(u["repo"] for u in _envelope(hub, chunk_id)["unlanded"]) == ["acme/gadget", "acme/widget"]


def _record(hub: HubHarness, chunk_id: str, nodes: dict[str, str], name: str, content: str) -> None:
    with chunk_unit(hub_store_connections(hub.engine), chunk_id) as unit:
        cast(IWriteChunkArtifactsRepository, hub.default_adapter(IReadChunkArtifactsRepository)).record_hub_artifact(
            chunk_id,
            node_id=nodes["deliver"],
            node_name="deliver",
            epoch=1,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            name=name,
            content=content,
            close_decision=decide_close_enqueue([WorkRef("default", "1")], lambda _: True),
            at=hub.clock.now(),
            transaction=unit,
        )
