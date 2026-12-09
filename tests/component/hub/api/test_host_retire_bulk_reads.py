"""A refused host retire reads the runners' holdings in a fixed number of statements (component tier).

``POST /api/hosts/{id}/retire`` without ``force`` reads the host's holdings twice — the handler's
route read and the service's holdings read — and decides the refusal before any write. Each is one
set-keyed read (`bzh:bulk-reconstitution`), so the refusal's statement count is equal with one runner
under the host and with several, each holding a route, and the 409 still names every runner's chunks."""

from __future__ import annotations

from pathlib import Path

from tests.support.scaffolding import HubHarness, build_hub, count_queries, pointer_token, seed_runner

_N = 4

_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: done
"""


def _hub_with_holding_runners(tmp_path: Path, n: int) -> tuple[HubHarness, str, list[str]]:
    hub = build_hub(tmp_path)
    added = hub.client.post("/api/hosts", json={"name": "box"})
    assert added.status_code == 201, added.text
    host_id = added.json()["host_id"]
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunks: list[str] = []
    for i in range(n):
        runner_id = f"rn_{i}"
        seed_runner(hub, runner_id)
        assert hub.client.post(f"/api/hosts/{host_id}/adoptions", json={"runner_ids": [runner_id]}).status_code == 200
        token = pointer_token({"source": "default", "ref": str(800 + i)})
        chunk_id = hub.client.post("/api/chunks", json={"tokens": [token]}).json()["chunk_id"]
        assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        claim = hub.client.post(
            "/api/fleet/routes",
            json={"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": "w1", "environment_ids": ["e1"]},
        )
        assert claim.status_code == 201, claim.text
        chunks.append(str(chunk_id))
    return hub, host_id, chunks


def _refused_retire(tmp_path: Path, n: int) -> int:
    """The statements a refused retire of a host with ``n`` holding runners costs, after checking the 409."""
    tmp_path.mkdir()
    hub, host_id, chunks = _hub_with_holding_runners(tmp_path, n)
    responses: list[tuple[int, str]] = []

    def retire() -> None:
        refused = hub.client.post(f"/api/hosts/{host_id}/retire", json={"by": "op"})
        responses.append((refused.status_code, refused.text))

    count = count_queries(hub.engine, retire)

    status, body = responses[0]
    assert status == 409, body
    assert all(chunk in body for chunk in chunks)
    assert hub.client.get("/api/runners/rn_0").json()["retired"] is False
    return count


def test_a_refused_host_retire_costs_the_same_statements_for_one_runner_and_many(tmp_path: Path) -> None:
    assert _refused_retire(tmp_path / "one", 1) == _refused_retire(tmp_path / "many", _N)
