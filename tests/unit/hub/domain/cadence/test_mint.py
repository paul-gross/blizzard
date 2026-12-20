"""The cadence mint's pure decisions: which holder a run reads, whether a re-read run moved, and the lock set's
canonical order — errand, then ranking — and the minted pointer's key."""

from __future__ import annotations

from datetime import UTC, datetime

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.domain.cadence.errands import ErrandKey, ErrandRun, LastRun, holder_of
from winter_fleet.hub.domain.cadence.mint import mint_lock_keys, run_moved
from winter_fleet.hub.domain.chunk.model import ChunkFacts, WorkRef
from winter_fleet.hub.domain.chunk.ports.queue import BACKLOG_RANKING_LOCK, READY_RANKING_LOCK
from winter_fleet.hub.domain.chunk.ports.work_refs import work_ref_lock
from winter_fleet.hub.domain.kernel.locks import LockNamespace
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.domain.urgency.services import default_lock_keys

_AT = datetime(2026, 11, 5, 19, tzinfo=UTC)
_LIVE = ChunkFacts(minted=True)
_STOPPED = ChunkFacts(minted=True, stopped=True, stopped_at=_AT)
_KEY = ErrandKey("chr_1", "scp_1")
_URGENCY = UrgencyId("urg_1")
_POINTER = WorkRef(source="hub", ref="7")


def _run(work_item_id: str, *, holder: ChunkFacts | None) -> ErrandRun:
    return ErrandRun(work_item_id, LastRun(minted_at=_AT, holder=holder_of({"ch": holder} if holder else {})))


def test_a_live_holder_outranks_a_newer_terminal_one() -> None:
    held = holder_of({"ch_1": _LIVE, "ch_2": _STOPPED})

    assert held is not None
    assert held.status is ChunkStatus.NOT_READY


def test_with_no_live_holder_the_newest_terminal_one_holds_and_none_holds_nothing() -> None:
    held = holder_of({"ch_1": ChunkFacts(minted=True, stopped=True, stopped_at=_AT.replace(hour=1)), "ch_2": _STOPPED})

    assert held is not None
    assert held.completed_at == _AT
    assert holder_of({}) is None


def test_a_run_moved_when_it_is_another_or_unfinished_or_newly_there() -> None:
    settled = _run("wi_1", holder=_STOPPED)

    assert not run_moved(None, None)
    assert not run_moved(settled, settled)
    assert run_moved(None, settled)
    assert run_moved(settled, _run("wi_2", holder=_STOPPED))
    assert run_moved(settled, _run("wi_1", holder=_LIVE))
    assert run_moved(settled, None)


def test_the_lock_set_sorts_the_errand_ahead_of_the_ranking_and_urgency_locks() -> None:
    promoting = mint_lock_keys(_KEY, promote=True, urgencies=default_lock_keys(_URGENCY), pointer=_POINTER)
    defaults = default_lock_keys(_URGENCY)

    assert sorted(promoting)[0].namespace is LockNamespace.CADENCE_ERRAND
    assert sorted(promoting)[1:3] == sorted([READY_RANKING_LOCK, BACKLOG_RANKING_LOCK])
    assert set(promoting[1:]) == {READY_RANKING_LOCK, BACKLOG_RANKING_LOCK, *defaults, work_ref_lock(_POINTER)}
    assert mint_lock_keys(_KEY, promote=False, urgencies=default_lock_keys(_URGENCY), pointer=_POINTER) == [
        promoting[0],
        *defaults,
        work_ref_lock(_POINTER),
    ]
    assert mint_lock_keys(
        ErrandKey("a,b", "c"), promote=False, urgencies=default_lock_keys(_URGENCY), pointer=_POINTER
    ) != mint_lock_keys(ErrandKey("a", "b,c"), promote=False, urgencies=default_lock_keys(_URGENCY), pointer=_POINTER)


def test_the_lock_set_locks_the_minted_chunks_pointer() -> None:
    for promote in (True, False):
        keys = mint_lock_keys(_KEY, promote=promote, urgencies=default_lock_keys(_URGENCY), pointer=_POINTER)

        assert [key for key in keys if key.namespace is LockNamespace.WORK_REF] == [work_ref_lock(_POINTER)]
