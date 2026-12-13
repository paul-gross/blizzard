"""Record a takeover, ask or requeue the way a test seeds one: inside a takeover-locked unit opened and committed for
the call."""

from __future__ import annotations

from typing import Any, Protocol, overload

from blizzard.runner.leases.asks import IWriteAskRepository
from blizzard.runner.leases.chunk_hold import IWriteChunkHoldUnits
from blizzard.runner.leases.operator_requests import IWriteRequeueRepository
from blizzard.runner.lifecycle.takeover import IWriteTakeoverRepository


def record_takeover_in_unit(store: IWriteTakeoverRepository, **fields: Any) -> int | None:
    """``store.record_takeover(**fields)`` on a fresh takeover-locked unit, committed when the call returns."""
    with store.locked_takeover() as unit:
        return store.record_takeover(unit=unit, **fields)


class IHoldingAskRepository(IWriteAskRepository, IWriteChunkHoldUnits, Protocol):
    """An ask store that also opens takeover-locked units."""


class IHoldingRequeueRepository(IWriteRequeueRepository, IWriteChunkHoldUnits, Protocol):
    """A requeue store that also opens takeover-locked units."""


@overload
def record_ask_in_unit(asks: IHoldingAskRepository, **fields: Any) -> None: ...
@overload
def record_ask_in_unit(asks: IWriteAskRepository, *, holds: IWriteChunkHoldUnits, **fields: Any) -> None: ...
def record_ask_in_unit(asks: Any, *, holds: IWriteChunkHoldUnits | None = None, **fields: Any) -> None:
    """``asks.record_ask(**fields)`` on a fresh takeover-locked unit, committed when the call returns. ``holds`` opens
    the unit where ``asks`` is an adapter that opens none."""
    with (holds or asks).locked_takeover() as unit:
        asks.record_ask(unit=unit, **fields)


@overload
def record_requeue_in_unit(requeues: IHoldingRequeueRepository, **fields: Any) -> None: ...
@overload
def record_requeue_in_unit(
    requeues: IWriteRequeueRepository, *, holds: IWriteChunkHoldUnits, **fields: Any
) -> None: ...
def record_requeue_in_unit(requeues: Any, *, holds: IWriteChunkHoldUnits | None = None, **fields: Any) -> None:
    """``requeues.record_requeue(**fields)`` on a fresh takeover-locked unit, committed when the call returns.
    ``holds`` opens the unit where ``requeues`` is an adapter that opens none."""
    with (holds or requeues).locked_takeover() as unit:
        requeues.record_requeue(unit=unit, **fields)
