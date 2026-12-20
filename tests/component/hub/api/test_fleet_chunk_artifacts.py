"""The narrow fleet artifact read and its envelope parity."""

from pathlib import Path

import pytest

from tests.support.scaffolding import build_hub, chunk_unit, hub_store_connections
from tests.support.write_fence_locks import Chunk
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore


def test_latest_artifacts_match_the_envelope_and_survive_completion(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk = Chunk(hub)
    assert chunk.complete("build", epoch=1, choice="fail")["outcome"] == "next"
    path = f"/api/fleet/chunks/{chunk.chunk_id}"
    envelope = hub.client.get(f"{path}/envelope")
    artifacts = hub.client.get(f"{path}/artifacts")
    assert envelope.status_code == artifacts.status_code == 200
    assert artifacts.json() == envelope.json()["artifacts"]
    assert artifacts.json()[0]["content"] == "n"

    chunk.lease(2)
    assert chunk.complete("build", epoch=2, choice="finish")["outcome"] == "done"
    ended = hub.client.get(f"{path}/artifacts")
    assert ended.status_code == 200
    assert ended.json()[0]["epoch"] == 2
    assert hub.client.get(f"{path}/envelope").status_code != 200


def test_unknown_and_deleted_chunks_have_the_envelope_refusal(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk = Chunk(hub)
    with chunk_unit(hub_store_connections(hub.engine), chunk.chunk_id) as tx:
        chunk.stores.record.record_deleted(chunk.chunk_id, by="operator", at=hub.clock.now(), transaction=tx)
    for chunk_id in ("ch_missing", chunk.chunk_id):
        path = f"/api/fleet/chunks/{chunk_id}"
        artifacts = hub.client.get(f"{path}/artifacts")
        envelope = hub.client.get(f"{path}/envelope")
        assert artifacts.status_code == envelope.status_code == 404
        assert {k: v for k, v in artifacts.json().items() if k != "instance"} == {
            k: v for k, v in envelope.json().items() if k != "instance"
        }


def test_read_does_not_load_the_chunk_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    chunk = Chunk(hub)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("full record read")

    monkeypatch.setattr(ChunkRecordStore, "get", forbidden)
    assert hub.client.get(f"/api/fleet/chunks/{chunk.chunk_id}/artifacts").status_code == 200
