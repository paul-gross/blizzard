"""A node's ``acts_on_hub`` from the mint to the graph read and the envelopes a runner is served, with the
``agent-access`` flag off and on (component tier)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.config_inputs import FLAG_REGISTRY
from tests.support.scaffolding import HubHarness, build_hub, ingest, report_lease
from winter_fleet.foundation.flags import Flags, resolve_flags

_YAML = """
name: operated
entry: set-up
nodes:
  set-up:
    acts_on_hub: true
    session: fresh
    prompt: set it up
    judgement:
      prompt: verdict?
      choices:
        pass: {description: ok, to: confirm}
  confirm:
    acts_on_hub: true
    prompt: confirm it
    judgement:
      prompt: verdict?
      choices:
        pass: {description: ok, to: build}
  build:
    session: fresh
    prompt: build it
    judgement:
      prompt: verdict?
      choices:
        pass: {description: ok, to: done}
"""


def _flags(*, on: bool) -> Flags:
    return resolve_flags(FLAG_REGISTRY, "hub", {"agent-access": on}).flags


def _pinned_chunk(hub: HubHarness) -> str:
    chunk_id = ingest(hub, [{"source": "default", "ref": "7"}])
    minted = hub.client.post("/api/graphs", json={"definition_yaml": _YAML})
    assert minted.status_code == 201, minted.text
    patched = hub.client.patch(f"/api/chunks/{chunk_id}", json={"graph_id": minted.json()["graph_id"]})
    assert patched.status_code == 202, patched.text
    return chunk_id


@pytest.mark.parametrize("on", [False, True])
def test_a_minted_node_reads_back_with_its_value_and_warns_only_while_the_flag_is_off(tmp_path: Path, on: bool) -> None:
    hub = build_hub(tmp_path, flags=_flags(on=on))

    minted = hub.client.post("/api/graphs", json={"definition_yaml": _YAML})

    assert minted.status_code == 201, minted.text
    warnings = [warning for warning in minted.json()["warnings"] if "agent-access" in warning]
    assert len(warnings) == (0 if on else 1)
    read = hub.client.get(f"/api/graphs/{minted.json()['graph_id']}").json()
    assert {node["name"]: node["acts_on_hub"] for node in read["nodes"]} == {
        "set-up": True,
        "confirm": True,
        "build": False,
    }


@pytest.mark.parametrize("on", [False, True])
def test_every_envelope_a_runner_is_served_carries_true_only_with_the_flag_on(tmp_path: Path, on: bool) -> None:
    hub = build_hub(tmp_path, flags=_flags(on=on))
    chunk_id = _pinned_chunk(hub)

    claimed = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e1"]},
    )
    assert claimed.status_code == 201, claimed.text
    first = claimed.json()["envelope"]
    assert first["node"]["acts_on_hub"] is on
    assert hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["node"]["acts_on_hub"] is on

    served: list[tuple[str, bool]] = []
    envelope = first
    for step in (1, 2):
        epoch = envelope["epoch"] + 1
        report_lease(hub, chunk_id, epoch=epoch, seq=step)
        applied = hub.client.post(
            f"/api/fleet/chunks/{chunk_id}/completions",
            json={
                "choice": "pass",
                "epoch": epoch,
                "runner_id": "r1",
                "from_node_id": envelope["node"]["node_id"],
                "artifacts": [],
                "route_token": claimed.json()["route_token"],
            },
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["next_envelope"] is not None, applied.text
        envelope = applied.json()["next_envelope"]
        served.append((envelope["node"]["node_name"], envelope["node"]["acts_on_hub"]))
    assert served == [("confirm", on), ("build", False)]
