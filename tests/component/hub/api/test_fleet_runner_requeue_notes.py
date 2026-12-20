"""A runner's ``requeue.noted`` fact on the batched push — component tier.

The note a person left with a runner's own requeue lands once per seq, only from the runner holding the chunk's
route, and never as a hub requeue: the chunk's status, route and escalation read as a requeue without a note would
leave them. A blank note lands nothing."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from tests.support.scaffolding import HubHarness, build_hub, hub_scoped, pointer_token, report_escalation, report_lease
from winter_fleet.hub.store import schema as s

_POINTER = {"source": "default", "ref": "9"}
_NOTE = "use the v2 schema"
_REQUEUED_AT = "2026-07-17T13:00:00+00:00"

_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: Build it.
    judgement:
      prompt: Assess the build.
      choices:
        pass:
          description: Built.
          to: done
"""


def _escalated(hub: HubHarness) -> str:
    """A chunk ``r1`` holds, escalated at epoch 1 — facts seq 1 and 2 of ``r1``'s push."""
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = hub.client.post("/api/chunks", json={"tokens": [pointer_token(_POINTER)]}).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    report_lease(hub, chunk_id, epoch=1, seq=1)
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]
    hub.clock.advance(timedelta(seconds=1))
    return chunk_id


def _push_note(hub: HubHarness, chunk_id: str, *, seq: int, note: str, runner_id: str = "r1") -> dict[str, Any]:
    resp = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": runner_id,
            "facts": [
                {
                    "seq": seq,
                    "kind": "requeue.noted",
                    "payload": {"chunk_id": chunk_id, "note": note, "at": _REQUEUED_AT},
                }
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _detail(hub: HubHarness, chunk_id: str) -> dict[str, Any]:
    resp = hub.client.get(f"/api/fleet/chunks/{chunk_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _standing(detail: dict[str, Any]) -> tuple[object, ...]:
    """What a hub requeue would move: status, route, escalation, epoch, and the hub's own requeues."""
    return detail["status"], detail["route"], detail["escalation"], detail["latest_epoch"], detail["requeues"]


def _stored(hub: HubHarness) -> list[str]:
    with hub.engine.connect() as conn:
        return list(conn.execute(hub_scoped(sa.select(s.runner_requeue_notes.c.note))).scalars().all())


def test_a_noted_runner_requeue_lands_once_under_the_runner_and_moves_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _escalated(hub)
    before = _standing(_detail(hub, chunk_id))

    ack = _push_note(hub, chunk_id, seq=3, note=_NOTE)
    replay = _push_note(hub, chunk_id, seq=3, note=_NOTE)

    assert (ack["applied"], ack["rejected"]) == ([3], [])
    assert (replay["applied"], replay["already_applied"]) == ([], [3])
    detail = _detail(hub, chunk_id)
    assert [(r["note"], r["requeued_at"]) for r in detail["runner_requeues"]] == [(_NOTE, _REQUEUED_AT)]
    assert detail["runner_requeues"][0]["runner_name"] == "r1"
    assert _standing(detail) == before
    assert detail["status"] == "needs_human"
    assert _stored(hub) == [_NOTE]


def test_a_note_from_a_runner_not_holding_the_route_is_rejected(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _escalated(hub)

    ack = _push_note(hub, chunk_id, seq=1, note=_NOTE, runner_id="r2")

    assert (ack["applied"], ack["rejected"]) == ([], [1])
    assert _detail(hub, chunk_id)["runner_requeues"] == []
    assert _stored(hub) == []


def test_a_blank_note_lands_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _escalated(hub)
    before = _standing(_detail(hub, chunk_id))

    ack = _push_note(hub, chunk_id, seq=3, note="  ")

    assert ack["applied"] == [3]
    detail = _detail(hub, chunk_id)
    assert detail["runner_requeues"] == []
    assert _standing(detail) == before
    assert _stored(hub) == []
