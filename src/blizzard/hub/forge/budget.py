"""Each forge key's rate budget — one per (forge, authority) pair, held per tenant beside the forge registry.

A budget learns from the readings its forge's answers carry, and turns its least important callers away before a
request is made once the remaining budget falls: ``landing`` while any remains, ``watching`` and ``sweeping`` above the
share of the limit the forge's :class:`~blizzard.hub.domain.config.forges.RateReserve` holds back from each. A budget
with no live reading — never heard from, answered without a reading, past its reset, or just restarted — admits every
caller; one marked spent by a forge refusal refuses every caller until that refusal lifts. How a forge's answer becomes
a reading or a refusal verdict is its kind's :class:`IForgeRateDialect`; this module holds only the arithmetic over
readings, free of any HTTP library."""

from __future__ import annotations

# Guards each budget's own reading, never a store write, and never held across a request.
# ast-grep-ignore: bzh:store-exclusive-write
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from blizzard.foundation.clock import IClock
from blizzard.foundation.roles import domain_model
from blizzard.hub.domain.config.forges import RateReserve
from blizzard.hub.forge.landing import ForgeRateLimited

#: The bucket every seam call is admitted against, and the one a reading lands in when the answer names none.
CORE_BUCKET = "core"


class ForgePriority(StrEnum):
    """How important a forge caller is; the less important, the earlier a falling budget turns it away."""

    LANDING = "landing"
    WATCHING = "watching"
    SWEEPING = "sweeping"


class BudgetNoticeKind(StrEnum):
    BUDGET_LOW = "forge-budget-low"
    RATE_LIMITED = "forge-rate-limited"


@domain_model
@dataclass(frozen=True)
class BudgetKey:
    """One budget's key: a forge and the authority its calls go out as; ``None`` is the forge's anonymous budget."""

    forge_id: str
    authority: str | None


@domain_model
@dataclass(frozen=True)
class BudgetReading:
    """What the forge last said of one bucket: its limit, what remains of it, and when it resets."""

    bucket: str
    limit: int
    remaining: int
    reset: datetime


class IForgeRateDialect(Protocol):
    """One forge kind's way of reading its answers: the rate reading an answer carries, and whether it is a rate
    refusal."""

    def reading(self, headers: Mapping[str, str], now: datetime) -> BudgetReading | None:
        """The reading an answer's headers carry; ``None`` when they carry no whole reading."""
        ...

    def refusal(self, status: int, headers: Mapping[str, str], message: str, now: datetime) -> datetime | None:
        """The instant a rate refusal lifts; ``None`` when the answer is no rate refusal."""
        ...


@domain_model
@dataclass(frozen=True)
class BudgetNotice:
    """A budget's once-per-window notice: its remaining first fell low enough to turn a caller away (``BUDGET_LOW``) or
    the forge refused one for its rate (``RATE_LIMITED``), with the last reading's remaining and limit when there is
    one."""

    kind: BudgetNoticeKind
    key: BudgetKey
    bucket: str
    remaining: int | None
    limit: int | None
    reset: datetime


class ForgeBudgetLow(ForgeRateLimited):
    """A forge call turned away before it was sent: its budget is too low for its caller's priority."""


def _admits(priority: ForgePriority, reading: BudgetReading, reserve: RateReserve) -> bool:
    match priority:
        case ForgePriority.LANDING:
            return reading.remaining > 0
        case ForgePriority.WATCHING:
            return reading.remaining * 100 > reading.limit * reserve.watching_pct
        case ForgePriority.SWEEPING:
            return reading.remaining * 100 > reading.limit * reserve.sweeping_pct


@domain_model
@dataclass
class _Budget:
    """One key's readings by bucket, its spent-until, and the window each notice kind was last queued for."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    readings: dict[str, BudgetReading] = field(default_factory=dict[str, BudgetReading])
    spent_until: datetime | None = None
    noticed: dict[BudgetNoticeKind, datetime] = field(default_factory=dict[BudgetNoticeKind, datetime])


class ForgeBudgets:
    """Every budget of one tenant, each made on its key's first use. It outlives every adapter, so an edit that
    rebuilds one keeps the budget its calls spend."""

    def __init__(
        self,
        *,
        clock: IClock,
        dialects: Callable[[str], IForgeRateDialect],
        reserve_for: Callable[[str], RateReserve],
    ) -> None:
        """``reserve_for`` answers a forge id's reserve in force; it is asked on every admit."""
        self._clock = clock
        self._dialects = dialects
        self._reserve_for = reserve_for
        self._budgets: dict[BudgetKey, _Budget] = {}
        self._notices: list[BudgetNotice] = []
        self._guard = threading.Lock()

    def admit(self, key: BudgetKey, priority: ForgePriority, bucket: str = CORE_BUCKET) -> None:
        """Return when ``key``'s budget admits a ``priority`` caller to ``bucket``; :class:`ForgeBudgetLow`, resuming
        at the reading's reset or the spent-until, when it does not."""
        reserve = self._reserve_for(key.forge_id)
        budget = self._budget(key)
        now = self._clock.now()
        with budget.lock:
            spent_until = budget.spent_until
            if spent_until is not None and now < spent_until:
                raise ForgeBudgetLow(spent_until, f"{key.forge_id}: spent until {spent_until}")
            reading = budget.readings.get(bucket)
            if reading is None or reading.reset <= now or _admits(priority, reading, reserve):
                return
            self._notice(budget, BudgetNoticeKind.BUDGET_LOW, key, bucket, reading, reading.reset)
        raise ForgeBudgetLow(
            reading.reset, f"{key.forge_id}: {reading.remaining}/{reading.limit} left is too low for {priority}"
        )

    def learn(self, key: BudgetKey, reading: BudgetReading) -> None:
        """Take ``reading`` as ``key``'s latest of its bucket."""
        budget = self._budget(key)
        with budget.lock:
            budget.readings[reading.bucket] = reading

    def spent(self, key: BudgetKey, resume_at: datetime, bucket: str = CORE_BUCKET) -> None:
        """Mark ``key``'s budget spent until ``resume_at``: the forge refused a call for its rate."""
        budget = self._budget(key)
        with budget.lock:
            if budget.spent_until is None or resume_at > budget.spent_until:
                budget.spent_until = resume_at
            self._notice(budget, BudgetNoticeKind.RATE_LIMITED, key, bucket, budget.readings.get(bucket), resume_at)

    def readings(self, key: BudgetKey) -> tuple[BudgetReading, ...]:
        """``key``'s last reading of each bucket, by bucket name."""
        budget = self._budget(key)
        with budget.lock:
            return tuple(budget.readings[name] for name in sorted(budget.readings))

    def forge_readings(self, forge_id: str) -> tuple[tuple[BudgetKey, BudgetReading], ...]:
        """The last reading of each bucket of every budget ``forge_id`` has been heard from under, by authority then
        bucket; the anonymous budget first."""
        with self._guard:
            keys = sorted((key for key in self._budgets if key.forge_id == forge_id), key=_by_authority)
        return tuple((key, reading) for key in keys for reading in self.readings(key))

    def sweeping(self, forge_id: str, authority: str | None, forge_kind: str) -> SweepingGate:
        """The gate ``sweeping`` callers outside the forge seam pass ``(forge_id, authority)``'s budget through,
        reading answers in ``forge_kind``'s dialect."""
        return SweepingGate(self, BudgetKey(forge_id, authority), self._clock, self._dialects(forge_kind))

    def drain_notices(self) -> tuple[BudgetNotice, ...]:
        """Every notice queued since the last drain, oldest first."""
        with self._guard:
            drained, self._notices = tuple(self._notices), []
        return drained

    def requeue_notices(self, notices: tuple[BudgetNotice, ...]) -> None:
        """Put back, ahead of any newer ones, notices a drain took but could not record."""
        with self._guard:
            self._notices = [*notices, *self._notices]

    def _budget(self, key: BudgetKey) -> _Budget:
        with self._guard:
            return self._budgets.setdefault(key, _Budget())

    def _notice(
        self,
        budget: _Budget,
        kind: BudgetNoticeKind,
        key: BudgetKey,
        bucket: str,
        reading: BudgetReading | None,
        reset: datetime,
    ) -> None:
        """Queue ``kind``'s notice unless one was already queued for this window. Called under ``budget.lock``."""
        window = budget.noticed.get(kind)
        if window is not None and self._clock.now() < window:
            return
        budget.noticed[kind] = reset
        notice = BudgetNotice(
            kind=kind,
            key=key,
            bucket=bucket,
            remaining=reading.remaining if reading is not None else None,
            limit=reading.limit if reading is not None else None,
            reset=reset,
        )
        with self._guard:
            self._notices.append(notice)


def _by_authority(key: BudgetKey) -> tuple[bool, str]:
    return (key.authority is not None, key.authority or "")


@dataclass(frozen=True)
class SweepingGate:
    """One key's budget bound at ``sweeping``: admission answered rather than raised, answers read in its forge kind's
    dialect."""

    budgets: ForgeBudgets
    key: BudgetKey
    clock: IClock
    dialect: IForgeRateDialect

    def admit(self) -> datetime | None:
        try:
            self.budgets.admit(self.key, ForgePriority.SWEEPING)
        except ForgeBudgetLow as exc:
            return exc.resume_at
        return None

    def learn(self, headers: Mapping[str, str]) -> None:
        reading = self.dialect.reading(headers, self.clock.now())
        if reading is not None:
            self.budgets.learn(self.key, reading)

    def refused(self, status: int, headers: Mapping[str, str], message: str) -> datetime | None:
        resume_at = self.dialect.refusal(status, headers, message, self.clock.now())
        if resume_at is not None:
            self.budgets.spent(self.key, resume_at)
        return resume_at
