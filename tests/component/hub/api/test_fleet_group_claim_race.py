"""The group/claim race is atomic (component tier).

Mirrors ``tests/component/hub/api/test_chunks_delete_claim_race.py``'s own interleaving pattern: ``GroupService``
holds the row lock over the survivor and every named merge id
(``bzh:store-exclusive-write``) across its whole fold, so a claim landing on the survivor
mid-fold can't interleave with the fold's own guard-check-then-write."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import cast

from tests.support.acts import person
from tests.support.scaffolding import build_hub, ingest
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.chunk.ports.work_refs import IReadChunkWorkRefsRepository, IWriteChunkWorkRefsRepository
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.operations.queue import GroupService


def _claim_body(chunk_id: str, runner: str = "r1") -> dict[str, object]:
    return {"chunk_id": chunk_id, "runner_id": runner, "workspace_id": "w1", "environment_ids": ["env-a"]}


def test_a_claim_blocks_while_a_group_holds_the_row_lock_mid_fold(tmp_path: Path) -> None:
    """Pause the fold mid-write and prove a concurrent claim on the survivor blocks on
    the same row lock; once released, the claim lands against the now-folded survivor."""
    hub = build_hub(tmp_path)
    survivor_id = ingest(hub, [{"source": "default", "ref": "survivor"}])
    target_id = ingest(hub, [{"source": "default", "ref": "target"}])

    entered_write = threading.Event()
    release_write = threading.Event()
    work_refs = cast(IWriteChunkWorkRefsRepository, hub.default_adapter(IReadChunkWorkRefsRepository))
    real_add_work_refs = work_refs.add_work_refs

    def _blocking_add_work_refs(
        chunk_id: str, pointers: list[WorkRef], *, at: datetime, transaction: LockedTransaction
    ) -> None:
        entered_write.set()
        assert release_write.wait(timeout=5), "test never released the fold's write"
        return real_add_work_refs(chunk_id, pointers, at=at, transaction=transaction)

    work_refs.add_work_refs = _blocking_add_work_refs

    group_result: dict[str, object] = {}

    def _group() -> None:
        group_result["result"] = hub.default_adapter(GroupService).group(survivor_id, [target_id], by=person())

    group_thread = threading.Thread(target=_group)
    group_thread.start()
    assert entered_write.wait(timeout=5), "the group never reached its (patched) write"

    claim_response: dict[str, object] = {}

    def _claim() -> None:
        resp = hub.client.post("/api/fleet/routes", json=_claim_body(survivor_id))
        claim_response["status"] = resp.status_code

    claim_thread = threading.Thread(target=_claim)
    claim_thread.start()
    claim_thread.join(timeout=0.3)
    assert claim_thread.is_alive(), "the claim completed while the group still held the row lock — not atomic"

    release_write.set()
    group_thread.join(timeout=5)
    claim_thread.join(timeout=5)

    assert "result" in group_result, group_result
    # The fold's write landed first, under the lock — the claim that resumes right after
    # wins against the now-folded survivor.
    assert claim_response["status"] == 201, claim_response
    detail = hub.client.get(f"/api/chunks/{survivor_id}").json()
    assert detail["status"] == "running"
    assert hub.client.get(f"/api/chunks/{target_id}").status_code == 404
