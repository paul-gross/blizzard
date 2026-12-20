"""The hub backstop and the runner gate agree on the checks gate (component tier).

Both sides call the one shared predicate ``ChecksGate.violated`` rather than each
re-derive "is a gated choice red?" inline; this drives both real decision sites over
one scenario matrix and asserts they reach the same verdict."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.runner_fakes import (
    FakeCheckRunner,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.runner_mint import new_mint
from tests.support.scaffolding import build_hub, make_ready, pointer_token, report_lease
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.judgement.check_runner import CheckOutcome
from winter_fleet.runner.loop.steps import Advance, Pull
from winter_fleet.runner.node_steps.submissions import ApplyReply

_POINTER = {"source": "default", "ref": "9"}
_CHOICES = [("pass", "complete and green"), ("fail", "incomplete")]

#: (id, requires_checks on `pass`, check results, expected: does the gate reject a `pass`?)
#: — rejected iff gated and any check is red.
_SCENARIOS = [
    ("gated-all-green", True, [("a", True), ("b", True)], False),
    ("gated-one-red", True, [("a", True), ("b", False)], True),
    ("gated-all-red", True, [("a", False)], True),
    ("ungated-red-is-fine", False, [("a", False)], False),
    ("ungated-green-is-fine", False, [("a", True)], False),
]

#: The same verdicts when the gated `pass` crosses graphs — the gate binds a migration choice too.
_CROSS_GRAPH_SCENARIOS = [
    ("cross-graph-gated-all-green", True, [("a", True), ("b", True)], False),
    ("cross-graph-gated-one-red", True, [("a", True), ("b", False)], True),
]


def _graph_yaml(requires_checks: bool, *, cross_graph: bool = False) -> str:
    destination = "graph:delivery" if cross_graph else "deliver"
    gate = "\n          requires_checks: true" if requires_checks else ""
    return f"""
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build.
    checks:
      - a
      - b
    judgement:
      prompt: |
        Assess.
      choices:
        pass:
          description: Complete and green.
          to: {destination}{gate}
        fail:
          description: Incomplete.
          to: build
  deliver:
    executor: hub
    action: pass
    judgement:
      choices:
        success:
          description: Delivered.
          to: done
        failure:
          description: Failed.
          to: build
"""


_DELIVERY_YAML = """
name: delivery
entry: land
nodes:
  land:
    executor: hub
    action: pass
    judgement:
      choices:
        success:
          description: Landed.
          to: done
        failure:
          description: Failed.
          to: land
"""


def _hub_rejects(
    tmp_path: Path, requires_checks: bool, results: list[tuple[str, bool]], *, cross_graph: bool = False
) -> bool:
    tmp_path.mkdir(parents=True, exist_ok=True)
    hub = build_hub(tmp_path)
    if cross_graph:
        assert hub.client.post("/api/graphs", json={"definition_yaml": _DELIVERY_YAML}).status_code == 201
    yaml = _graph_yaml(requires_checks, cross_graph=cross_graph)
    assert hub.client.post("/api/graphs", json={"definition_yaml": yaml}).status_code == 201
    chunk_id = hub.client.post("/api/chunks", json={"tokens": [pointer_token(_POINTER)]}).json()["chunk_id"]
    make_ready(hub, chunk_id)
    route = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    ).json()
    node_id = route["envelope"]["node"]["node_id"]
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=route["route_token"])
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={
            "choice": "pass",
            "epoch": 1,
            "runner_id": "r1",
            "route_token": route["route_token"],
            "from_node_id": node_id,
            "check_results": [{"command": c, "passed": p} for c, p in results],
            "artifacts": [
                {
                    "name": "w",
                    "kind": "git_commit",
                    "repo": "acme/w",
                    "branch_name": "b",
                    "commit_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                }
            ],
        },
    )
    return resp.json()["outcome"] == "failure"


def _runner_fails(tmp_path: Path, requires_checks: bool, results: list[tuple[str, bool]]) -> bool:
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    clock = FixedClock(datetime(2026, 7, 25, tzinfo=UTC))
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_b",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=clock.now(),
            )
        )
    )
    store.record_spawn(
        "lease_b",
        pid=100,
        process_start_time="s",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=clock.now(),
    )
    store.record_binding(
        chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=clock.now(), workspace_id="ws1"
    )

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        checks=["a", "b"],
        requires_checks={"pass"} if requires_checks else set(),
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.DONE)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="s", pgid=100), verdict="pass"
    )
    check_runner = FakeCheckRunner({c: CheckOutcome(passed=p, output_tail="") for c, p in results})
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        check_runner=check_runner,
        clock=clock,
    )
    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()
    # A gate failure buffers no completion; an accepted `pass` buffers exactly one.
    return hub.completions == []


@pytest.mark.parametrize(
    ("requires_checks", "results", "expected_reject", "cross_graph"),
    [pytest.param(rc, r, e, False, id=i) for i, rc, r, e in _SCENARIOS]
    + [pytest.param(rc, r, e, True, id=i) for i, rc, r, e in _CROSS_GRAPH_SCENARIOS],
)
def test_hub_and_runner_agree_on_the_checks_gate(
    tmp_path: Path, requires_checks: bool, results: list[tuple[str, bool]], expected_reject: bool, cross_graph: bool
) -> None:
    """One scenario, both real decision sites, same verdict — and the verdict is expected."""
    hub_rejects = _hub_rejects(tmp_path / "hub", requires_checks, results, cross_graph=cross_graph)
    runner_fails = _runner_fails(tmp_path / "runner", requires_checks, results)

    assert hub_rejects == runner_fails, (
        f"checks-gate drift: the hub backstop {'rejects' if hub_rejects else 'accepts'} this "
        f"submission while the runner {'fences' if runner_fails else 'accepts'} it — the two must "
        f"share `ChecksGate` so a worker the runner fences is never let through by the hub."
    )
    assert hub_rejects is expected_reject
    assert runner_fails is expected_reject
