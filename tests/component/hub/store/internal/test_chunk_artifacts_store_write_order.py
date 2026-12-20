"""Delivery markers read back in durable write order (``artifacts.seq``), not by id —
two ids minted in one millisecond sort on their random suffix, not on write order."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from tests.support.scaffolding import build_hub, chunk_unit, hub_store_connections, ingest
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryRead
from winter_fleet.hub.domain.chunk.model import ChunkFacts, WorkRef, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository, IWriteChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission

# Same millisecond prefix; the later write gets the lexically smaller id.
_INVERTED_IDS = ("01K6DZZZZZZZZZZZZZZZZZZZZZ", "01K6DZZZZZ0000000000000000")


def test_same_millisecond_marker_writes_read_back_in_write_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    at = hub.clock.now()
    writer = cast(IWriteChunkArtifactsRepository, hub.default_adapter(IReadChunkArtifactsRepository))
    with chunk_unit(hub_store_connections(hub.engine), chunk_id) as unit:
        assert writer.record_hub_artifact(
            chunk_id,
            node_id="nd_deliver",
            node_name="deliver",
            epoch=1,
            name="delivery-pr/acme/one/2",
            content="not json",
            at=at,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            close_decision=decide_close_enqueue([WorkRef(source="default", ref="1")], lambda _: True),
            transaction=unit,
        ).wrote
    minted: Iterator[str] = iter(_INVERTED_IDS)

    def inverted_mint(cls: type[Id], prefix: str, clock: IClock) -> Id:
        return cls(prefix, next(minted))

    monkeypatch.setattr(Id, "mint", classmethod(inverted_mint))
    for number in (3, 4):
        with chunk_unit(hub_store_connections(hub.engine), chunk_id) as unit:
            assert writer.record_hub_artifact(
                chunk_id,
                node_id="nd_deliver",
                node_name="deliver",
                epoch=1,
                name=f"delivery-pr/acme/one/{number}",
                content=f'{{"repo":"acme/one","number":{number},"url":"http://forge/acme/one/pull/{number}"}}',
                at=at,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=False,
                close_decision=decide_close_enqueue([WorkRef(source="default", ref="1")], lambda _: True),
                transaction=unit,
            ).wrote

    sources = hub.default_adapter(IReadChunkArtifactsRepository).delivery_sources_for([chunk_id])[chunk_id]

    assert [m.name for m in sources.pr_markers] == ["delivery-pr/acme/one/3", "delivery-pr/acme/one/4"]
    view = DeliveryRead.of(ChunkFacts(minted=True), sources)
    assert [p.number for p in view.open_prs] == [4]
    assert [p.number for p in view.closed_prs] == [3]
    loaded = hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)
    assert [m.name for m in loaded if m.name.startswith("delivery-pr/")] == [
        "delivery-pr/acme/one/2",
        "delivery-pr/acme/one/3",
        "delivery-pr/acme/one/4",
    ]
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert [p["number"] for p in detail["open_prs"]] == [4]
