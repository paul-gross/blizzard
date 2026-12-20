"""The completion route's published events, whole (component tier): every field of every frame
each completion shape emits, in order. Minted ids read as what they name — a graph by its name and
mint order, a fact key by its table — so a frame enriched from the wrong state shows."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.support.gate_decisions import GATE_YAML
from tests.support.scaffolding import HubHarness, build_hub, emitted_events, ingest, report_lease
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore

_FLOW_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: Build.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: On to review.
          to: review
        migrate:
          description: Hand off to triage.
          to: graph:triage
        unfulfillable:
          description: A step no worker can complete.
          to: escalate
  review:
    executor: runner
    prompt: Review.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Done.
          to: done
"""

_TRIAGE_YAML = """
name: triage
entry: build
nodes:
  build:
    executor: runner
    prompt: Triage.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Done.
          to: done
"""

_TRIAGE_ON_GATE_YAML = """
name: triage
entry: build
nodes:
  build:
    executor: runner
    judgement:
      by: human
      choices:
        approve:
          description: Done.
          to: done
        reject:
          description: Again.
          to: build
"""

_TRIAGE_ON_HUB_YAML = """
name: triage
entry: build
nodes:
  build:
    executor: hub
    action: pass
    judgement:
      choices:
        success:
          description: Delivered.
          to: done
        failure:
          description: Failed to deliver.
          to: build
"""


class _Chunk:
    """One claimed chunk on ``graph_yaml``, with ``more`` graphs minted ahead of its claim."""

    def __init__(self, hub: HubHarness, graph_yaml: str = _FLOW_YAML, *more: str) -> None:
        self.hub = hub
        for definition in (graph_yaml, *more):
            self.mint(definition)
        self.chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
        claim = hub.client.post(
            "/api/fleet/routes",
            json={"chunk_id": self.chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
        )
        assert claim.status_code == 201, claim.text
        self.node_id: str = claim.json()["envelope"]["node"]["node_id"]
        report_lease(hub, self.chunk_id, epoch=1, seq=1)

    def mint(self, definition_yaml: str) -> None:
        self.hub.clock.advance(timedelta(seconds=1))  # two mints of one name order by their mint instant
        minted = self.hub.client.post("/api/graphs", json={"definition_yaml": definition_yaml})
        assert minted.status_code == 201, minted.text

    def complete(self, choice: str) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
        """The outcome of taking ``choice``, and the events the request published."""
        since = self.hub.events.latest_id()
        resp = self.hub.client.post(
            f"/api/fleet/chunks/{self.chunk_id}/completions",
            json={"choice": choice, "epoch": 1, "runner_id": "r1", "from_node_id": self.node_id, "artifacts": []},
        )
        assert resp.status_code == 200, resp.text
        return resp.json()["outcome"], [self._read(e) for e in emitted_events(self.hub, since=since)]

    def _read(self, event: dict[str, str]) -> tuple[str, dict[str, Any]]:
        payload: dict[str, Any] = json.loads(event["data"])
        graphs: dict[str, str] = {}
        minted: dict[str, int] = {}
        for summary in sorted(self.hub.client.get("/api/graphs").json(), key=lambda g: g["graph_id"]):
            minted[summary["name"]] = minted.get(summary["name"], 0) + 1
            graphs[summary["graph_id"]] = f"{summary['name']}#{minted[summary['name']]}"
        if "chunk_id" in payload:
            assert payload["chunk_id"] == self.chunk_id
            payload["chunk_id"] = "<chunk>"
        if "graph_id" in payload:
            payload["graph_id"] = graphs[payload["graph_id"]]
        for field in ("project_id", "decision_id"):
            if payload.get(field) is not None:
                payload[field] = f"<{field}>"
        if payload.get("key") is not None:
            payload["key"] = payload["key"].split(":")[0]
        return event["event"], payload


_Events = list[tuple[str, dict[str, Any]]]

_QUEUE: tuple[str, dict[str, Any]] = ("queue-changed", {})
_GATE: tuple[str, dict[str, Any]] = (
    "decision-opened",
    {"chunk_id": "<chunk>", "decision_id": "<decision_id>", "key": "decisions", "project_id": "<project_id>"},
)


def _frame(**fields: Any) -> tuple[str, dict[str, Any]]:
    """A ``chunk-changed`` event of the claimed chunk, carrying exactly ``fields`` beside what every frame here does."""
    return "chunk-changed", {"chunk_id": "<chunk>", "project_id": "<project_id>", "terminal": False, **fields}


def _held(**fields: Any) -> tuple[str, dict[str, Any]]:
    """:func:`_frame` while ``r1`` still holds the chunk's route."""
    return _frame(runner_id="r1", runner_name="r1", **fields)


def test_a_transition_and_its_replay(tmp_path: Path) -> None:
    chunk = _Chunk(build_hub(tmp_path))
    advanced: dict[str, Any] = {
        "cause": "node-completed",
        "graph_id": "default-delivery#1",
        "prev_node": "build",
        "node": "review",
        "status": "running",
        "prev_status": "running",
    }

    assert chunk.complete("pass") == (
        "next",
        [_held(**advanced, key="transitions", transition_from="build", transition_to="review")],
    )
    assert chunk.complete("pass") == ("next", [_held(**advanced)])


@pytest.mark.parametrize("choice", ["unfulfillable", "migrate"], ids=["escalate-choice", "unresolvable-target"])
def test_an_escalation_and_its_replay(tmp_path: Path, choice: str) -> None:
    chunk = _Chunk(build_hub(tmp_path))
    parked: dict[str, Any] = {
        "cause": "node-completed",
        "graph_id": "default-delivery#1",
        "node": "build",
        "status": "needs_human",
    }

    assert chunk.complete(choice) == ("parked_at_gate", [_held(**parked, prev_status="running")])
    assert chunk.complete(choice) == ("parked_at_gate", [_held(**parked, prev_status="needs_human")])


def test_a_cross_graph_migration_and_its_replay(tmp_path: Path) -> None:
    chunk = _Chunk(build_hub(tmp_path), _FLOW_YAML, _TRIAGE_YAML)
    landed: dict[str, Any] = {"graph_id": "triage#1", "node": "build", "status": "ready"}

    assert chunk.complete("migrate") == (
        "migrated",
        [_frame(**landed, cause="migrated", key="chunk_migrations", prev_status="running"), _QUEUE],
    )
    assert chunk.complete("migrate") == (
        "migrated",
        [_frame(**landed, cause="node-completed", prev_status="ready")],
    )


def test_a_replay_that_read_its_record_before_the_migration_landed_frames_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk = _Chunk(build_hub(tmp_path), _FLOW_YAML, _TRIAGE_YAML)
    stale = chunk.hub.default_adapter(IReadChunkRecordRepository).get(chunk.chunk_id)
    assert chunk.complete("migrate")[0] == "migrated"
    # The replay's first record read answers as one taken just ahead of the migration's commit.
    original = ChunkRecordStore.get
    answers = [stale]

    def stale_once(store: ChunkRecordStore, chunk_id: str) -> Chunk | None:
        return answers.pop() if answers else original(store, chunk_id)

    monkeypatch.setattr(ChunkRecordStore, "get", stale_once)

    assert chunk.complete("migrate") == (
        "migrated",
        [_frame(cause="node-completed", graph_id="triage#1", node="build", status="ready", prev_status="ready")],
    )
    assert answers == []


def test_a_cross_graph_migration_landing_on_a_gate(tmp_path: Path) -> None:
    chunk = _Chunk(build_hub(tmp_path), _FLOW_YAML, _TRIAGE_ON_GATE_YAML)

    assert chunk.complete("migrate") == (
        "migrated",
        [
            _frame(
                cause="migrated",
                key="chunk_migrations",
                graph_id="triage#1",
                node="build",
                status="waiting_on_human",
                prev_status="running",
            ),
            _QUEUE,
            _GATE,
        ],
    )


def test_a_cross_graph_migration_landing_on_a_hub_node(tmp_path: Path) -> None:
    chunk = _Chunk(build_hub(tmp_path), _FLOW_YAML, _TRIAGE_ON_HUB_YAML)

    assert chunk.complete("migrate") == (
        "hub_node_taken",
        [
            _held(
                cause="node-completed",
                graph_id="triage#1",
                node="build",
                status="delivering",
                prev_status="running",
            )
        ],
    )


def test_a_follow_latest_landing_migration(tmp_path: Path) -> None:
    chunk = _Chunk(build_hub(tmp_path, follow_latest=True))
    chunk.mint(_FLOW_YAML)

    assert chunk.complete("pass") == (
        "migrated",
        [
            _frame(
                cause="migrated",
                key="chunk_migrations",
                graph_id="default-delivery#2",
                node="review",
                status="ready",
                prev_status="running",
            ),
            _QUEUE,
        ],
    )


def test_a_gate_opening_and_its_replay(tmp_path: Path) -> None:
    chunk = _Chunk(build_hub(tmp_path), GATE_YAML)
    parked: dict[str, Any] = {
        "cause": "node-completed",
        "graph_id": "default-delivery#1",
        "node": "approve-gate",
        "prev_node": "build",
        "status": "waiting_on_human",
    }

    assert chunk.complete("pass") == (
        "parked_at_gate",
        [
            _held(
                **parked,
                key="transitions",
                prev_status="running",
                transition_from="build",
                transition_to="approve-gate",
            ),
            _GATE,
        ],
    )
    assert chunk.complete("pass") == ("parked_at_gate", [_held(**parked, prev_status="waiting_on_human"), _GATE])
