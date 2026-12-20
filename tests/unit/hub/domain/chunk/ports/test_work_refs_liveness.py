"""The live-holder tie-break and the held-work-ref statuses — pure functions over hand-built facts (unit tier)."""

from __future__ import annotations

from datetime import UTC, datetime

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.domain.chunk.model import ChunkFacts, LeaseFact, RouteCreatedFact, WorkRef
from winter_fleet.hub.domain.chunk.ports.work_refs import (
    held_work_ref_statuses,
    resolve_live_holder,
    resolve_live_holders,
)

_T0 = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_A = WorkRef(source="default", ref="1")
_B = WorkRef(source="default", ref="2")
_C = WorkRef(source="default", ref="3")

_READY = ChunkFacts(minted=True, promoted=True)
_STOPPED = ChunkFacts(minted=True, stopped=True, stopped_at=_T0)
_RUNNING = ChunkFacts(
    minted=True,
    leases=[LeaseFact(epoch=1, minted_at=_T0)],
    routes_created=[RouteCreatedFact(created_at=_T0)],
)


def test_the_lowest_live_id_holds_and_a_terminal_one_never_does() -> None:
    facts = {"ch_a": _STOPPED, "ch_b": _RUNNING, "ch_c": _READY}

    assert resolve_live_holder(["ch_c", "ch_a", "ch_b"], facts) == "ch_b"
    assert resolve_live_holder(["ch_a"], facts) is None


def test_a_candidate_without_facts_reads_as_ready_and_holds() -> None:
    assert resolve_live_holder(["ch_unrecorded"], {}) == "ch_unrecorded"


def test_pointers_resolve_independently_and_an_unheld_one_has_no_entry() -> None:
    facts = {"ch_a": _STOPPED, "ch_b": _RUNNING, "ch_c": _READY}
    rows = [(_A, "ch_c"), (_A, "ch_b"), (_B, "ch_a"), (_C, "ch_c")]

    assert resolve_live_holders(rows, facts) == {_A: "ch_b", _C: "ch_c"}


def test_held_work_refs_keep_only_rows_whose_chunk_holds_with_its_status() -> None:
    statuses = {"ch_a": ChunkStatus.STOPPED, "ch_b": ChunkStatus.RUNNING}
    rows = [(_A, "ch_a"), (_B, "ch_b"), (_C, "ch_minted_after_the_statuses")]

    assert held_work_ref_statuses(rows, statuses) == {_B: ChunkStatus.RUNNING}
