"""The facts read of a chunk already loaded answers exactly what ``load_facts`` answers for its id (component tier)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import HubHarness, build_hub, chunk_stores, hub_store_connections, ingest, report_lease
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits


def _minted(hub: HubHarness) -> str:
    return ingest(hub, [{"source": "default", "ref": "minted"}], promote=False)


def _grouped_survivor(hub: HubHarness) -> str:
    survivor = ingest(hub, [{"source": "default", "ref": "survivor"}])
    folded = ingest(hub, [{"source": "default", "ref": "folded"}])
    resp = hub.client.post(f"/api/chunks/{survivor}/group", json={"merge_chunk_ids": [folded]})
    assert resp.status_code == 200, resp.text
    return survivor


def _terminal(hub: HubHarness) -> str:
    chunk_id = ingest(hub, [{"source": "default", "ref": "stopped"}])
    assert hub.client.post(f"/api/chunks/{chunk_id}/stop", json={}).status_code == 202
    return chunk_id


def _bounced(hub: HubHarness) -> str:
    chunk_id = ingest(hub, [{"source": "default", "ref": "bounced"}])
    report_lease(hub, chunk_id, epoch=1, seq=1)
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id]) as unit:
        assert chunk_stores(hub.engine, hub.clock).escalations.record_bounce(
            chunk_id,
            epoch=1,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause="conflict",
            envelope="{}",
            at=hub.clock.now(),
            transaction=unit,
        )
    return chunk_id


@pytest.mark.parametrize("seed", [_minted, _grouped_survivor, _terminal, _bounced])
def test_the_facts_of_a_loaded_chunk_equal_its_load_facts(tmp_path: Path, seed: Callable[[HubHarness], str]) -> None:
    hub = build_hub(tmp_path)
    chunk_id = seed(hub)
    records = hub.default_adapter(IReadChunkRecordRepository)
    facts = hub.default_adapter(IReadChunkFactsRepository)
    chunk = records.get(chunk_id)
    assert chunk is not None

    expected = facts.load_facts(chunk_id)

    assert expected is not None
    assert facts.facts_of(chunk) == expected
    with hub.default_adapter(IHubReadUnits).read() as unit:
        assert facts.facts_of(chunk, transaction=unit) == expected
