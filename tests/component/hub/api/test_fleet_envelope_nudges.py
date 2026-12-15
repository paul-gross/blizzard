"""A runner node's authored ``nudges`` reaches the envelope read over HTTP (component tier)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.scaffolding import build_hub, ingest

_YAML = """
name: nudged
entry: build
nodes:
  build:
    executor: runner
    prompt: build it
{nudges}    judgement:
      prompt: verdict?
      choices:
        pass: {{description: ok, to: done}}
"""


@pytest.mark.parametrize(("authored", "expected"), [("    nudges: 2\n", 2), ("    nudges: 0\n", 0), ("", None)])
def test_the_node_nudges_reach_the_envelope(tmp_path: Path, authored: str, expected: int | None) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "7"}])
    minted = hub.client.post("/api/graphs", json={"definition_yaml": _YAML.format(nudges=authored)})
    assert minted.status_code == 201, minted.text
    patched = hub.client.patch(f"/api/chunks/{chunk_id}", json={"graph_id": minted.json()["graph_id"]})
    assert patched.status_code == 202, patched.text

    resp = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope")

    assert resp.status_code == 200, resp.text
    assert resp.json()["node"]["nudges"] == expected
