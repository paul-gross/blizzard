"""Pinning tests for hub-delivery decisions that were previously defended only by prose
(``bzh:mutation-review-selection``).

Each test here converts one comment-defended decision into an assertion that fails if the
decision is reverted. Grouped by the module whose decision they pin.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.chunk_units import chunk_unit
from tests.support.github_double import GitHubDouble
from tests.support.pin_hub_delivery_world import mint_and_claim, writable
from tests.support.scaffolding import HubHarness, build_hub, hub_store_connections, report_lease
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.hub.domain.actions.declarations import UnconvergedDeliveryError
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import WorkRef, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission

# -- hub_node: an unconverged delivery routes the failure edge ------------------------


def _seed_at_deliver_with_two_branches_for_one_repo(hub: HubHarness, chunk_id: str, nodes: dict[str, str]) -> None:
    """Place the chunk at ``deliver`` carrying two ``git_commit`` artifacts naming ONE repo
    on different branches at the same epoch — a chunk that worked the repo across two
    environments and never converged."""
    rows = [
        StoredArtifact(
            kind=ArtifactKind.GIT_COMMIT,
            name="w",
            data=f"{branch}:{commit * 40}",
            repo="acme/widget",
            forge=None,
            artifact_id=Id.mint(IdPrefix.ARTIFACT, hub.clock).value,
            chunk_id=chunk_id,
            node_id=nodes["build"],
            node_name="build",
            epoch=1,
        )
        for branch, commit in (("feat/from-e1", "a"), ("feat/from-e2", "b"))
    ]
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id]) as tx:
        writable(hub).record_transition(
            transition_id="tr_seed_deliver",
            close_decision=decide_close_enqueue([WorkRef("default", "1")], lambda _: True),
            chunk_id=chunk_id,
            from_node_id=None,
            to_node_id=nodes["deliver"],
            choice_name=None,
            epoch=1,
            runner_id="r1",
            at=hub.clock.now(),
            artifacts=rows,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            transaction=tx,
            starts_next=False,
        )


def test_an_unconverged_delivery_routes_the_failure_edge_instead_of_escaping_the_tick(tmp_path: Path) -> None:
    """A defect in what reached the node, not a fault in running it: the executor routes
    `deliver`'s authored `failure` edge and records the reason as an artifact, rather than
    letting the error escape and re-crash the tick on every poll."""
    double = GitHubDouble()
    hub = build_hub(tmp_path, forges=double.forges)
    chunk_id, nodes = mint_and_claim(hub)
    _seed_at_deliver_with_two_branches_for_one_repo(hub, chunk_id, nodes)
    report_lease(hub, chunk_id, epoch=1, seq=1)

    try:
        outcome = hub.turn_outcome(chunk_id)
    except UnconvergedDeliveryError as exc:
        pytest.fail(f"an unconverged set must route `failure`, not escape the tick: {exc}")

    assert outcome == "failure"
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["current_node_name"] == "resolve"
    assert double.calls == [], "land must never reach the forge for an unconverged set"
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert any("unconverged-delivery" in a["name"] for a in detail["artifacts"]), detail["artifacts"]
