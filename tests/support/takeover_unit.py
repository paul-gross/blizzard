"""Record a takeover, ask or requeue the way a test seeds one: inside a takeover-locked unit opened and committed for
the call."""

from __future__ import annotations

from typing import Any, cast

from blizzard.runner.leases.asks import IWriteAskRepository
from blizzard.runner.leases.chunk_hold import IWriteChunkHoldUnits
from blizzard.runner.leases.operator_requests import IWriteRequeueRepository
from blizzard.runner.lifecycle.takeover import IWriteTakeoverRepository


def record_takeover_in_unit(store: IWriteTakeoverRepository, **fields: Any) -> int | None:
    """``store.record_takeover(**fields)`` on a fresh takeover-locked unit, committed when the call returns."""
    with store.locked_takeover() as unit:
        return store.record_takeover(unit=unit, **fields)


def record_ask_in_unit(asks: IWriteAskRepository, *, holds: IWriteChunkHoldUnits | None = None, **fields: Any) -> None:
    """``asks.record_ask(**fields)`` on a fresh takeover-locked unit, committed when the call returns. ``holds`` opens
    the unit where ``asks`` is an adapter that opens none."""
    with (holds or cast(IWriteChunkHoldUnits, asks)).locked_takeover() as unit:
        asks.record_ask(unit=unit, **fields)


def record_requeue_in_unit(
    requeues: IWriteRequeueRepository, *, holds: IWriteChunkHoldUnits | None = None, **fields: Any
) -> None:
    """``requeues.record_requeue(**fields)`` on a fresh takeover-locked unit, committed when the call returns.
    ``holds`` opens the unit where ``requeues`` is an adapter that opens none."""
    with (holds or cast(IWriteChunkHoldUnits, requeues)).locked_takeover() as unit:
        requeues.record_requeue(unit=unit, **fields)
