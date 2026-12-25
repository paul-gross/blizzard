"""``step_starts`` through a hub step — component tier.

A transition onto a hub step starts nothing; the step's first turn starts its visit, entered by the movement that
brought the chunk there, and a later poll starts none. The step's exit ends the row and, onto a runner's step of the
held chunk, starts that one; a landing ends it with the chunk. A detach mid-step ends the row and the next turn starts
it again."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from tests.support.hub_command_graphs import (
    ALWAYS_PENDING_GRAPH_YAML,
    HUB_CMD_GRAPH_YAML,
    post_build_pass,
    to_merge_node,
)
from tests.support.scaffolding import HubHarness, build_hub
from tests.support.step_start_rows import StartRow, newest_id, starts
from winter_fleet.hub.store import schema as s
from winter_fleet.tools.invariants import hub_invariants


def _assert_agrees(hub: HubHarness) -> None:
    assert [v for v in hub_invariants(hub.engine).run() if v.invariant == "hub:step-start-agrees"] == []


def _at_merge(hub: HubHarness, graph_yaml: str) -> tuple[str, str, str]:
    """A chunk ``r1`` claimed at ``build`` and passed onto the hub step ``merge``, no turn taken;
    ``(chunk_id, build_node_id, merge_node_id)``."""
    chunk_id, build, graph = to_merge_node(hub, graph_yaml=graph_yaml)
    hub.clock.advance(timedelta(seconds=1))
    resp = post_build_pass(hub, chunk_id, build, 1)
    assert resp.status_code == 200, resp.text
    merge = graph.node_by_name("merge")
    assert merge is not None
    return chunk_id, build, merge.node_id


def test_a_transition_onto_a_hub_step_starts_none_until_its_first_turn(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, build, merge = _at_merge(hub, ALWAYS_PENDING_GRAPH_YAML)

    claimed = starts(hub, chunk_id)
    assert [(r.node_id, r.live) for r in claimed] == [(build, False)]
    _assert_agrees(hub)

    hub.clock.advance(timedelta(seconds=1))
    hub.take_turns()

    rows = starts(hub, chunk_id)
    entered_by = f"transition:{newest_id(hub, s.transitions, chunk_id)}"
    assert rows == [*claimed, StartRow(merge, entered_by, None, live=True)]
    _assert_agrees(hub)


def test_a_later_poll_of_the_hub_step_starts_none(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _build, _merge = _at_merge(hub, ALWAYS_PENDING_GRAPH_YAML)
    hub.take_turns()
    first = starts(hub, chunk_id)

    hub.clock.advance(timedelta(seconds=31))
    hub.take_turns()

    assert starts(hub, chunk_id) == first
    _assert_agrees(hub)


def test_a_detach_during_a_hub_step_ends_its_row_and_the_next_turn_starts_it_again(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _build, merge = _at_merge(hub, ALWAYS_PENDING_GRAPH_YAML)
    hub.take_turns()
    entered_by = starts(hub, chunk_id)[-1].entered_by

    hub.clock.advance(timedelta(seconds=1))
    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202

    assert not starts(hub, chunk_id)[-1].live
    _assert_agrees(hub)

    hub.clock.advance(timedelta(seconds=31))
    hub.take_turns()

    *_, ended, restarted = starts(hub, chunk_id)
    assert (ended.node_id, ended.live) == (merge, False)
    assert restarted == StartRow(merge, entered_by, None, live=True)
    _assert_agrees(hub)


def test_a_hub_step_exit_onto_a_runner_step_starts_the_held_chunks_next_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    failing = HUB_CMD_GRAPH_YAML.replace("with: {choice: [success]}", "with: {choice: [failure]}")
    chunk_id, build, merge = _at_merge(hub, failing)

    hub.settle_turns()

    rows = starts(hub, chunk_id)
    assert [(r.node_id, r.live) for r in rows] == [(build, False), (merge, False), (build, True)]
    assert rows[-1] == StartRow(build, f"transition:{newest_id(hub, s.transitions, chunk_id)}", None, live=True)
    _assert_agrees(hub)


_TRIAGE_YAML = """
name: triage
entry: triage
nodes:
  triage:
    executor: runner
    prompt: Triage it.
    judgement:
      prompt: Assess the triage.
      choices:
        pass:
          description: Triaged.
          to: done
"""


def test_a_hub_step_exit_that_migrates_ends_its_row(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _TRIAGE_YAML}).status_code == 201
    migrating = HUB_CMD_GRAPH_YAML.replace("with: {choice: [success]}", "with: {choice: [failure]}").replace(
        "Failed to land.\n          to: build", "Failed to land.\n          to: graph:triage"
    )
    assert "graph:triage" in migrating
    chunk_id, build, merge = _at_merge(hub, migrating)

    hub.settle_turns()

    assert newest_id(hub, s.chunk_migrations, chunk_id)
    assert [(r.node_id, r.live) for r in starts(hub, chunk_id)] == [(build, False), (merge, False)]
    _assert_agrees(hub)


def test_a_hub_step_exit_to_done_ends_its_row(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, build, merge = _at_merge(hub, HUB_CMD_GRAPH_YAML)

    hub.settle_turns()

    assert [(r.node_id, r.live) for r in starts(hub, chunk_id)] == [(build, False), (merge, False)]
    _assert_agrees(hub)
