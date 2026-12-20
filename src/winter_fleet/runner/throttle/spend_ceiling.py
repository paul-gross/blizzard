"""SPEND CEILING — engage the local pause brake once the runner's rolling-window spend reaches its ceiling."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.throttle.pause import IReadPauseRepository, spend_ceiling_reason
from winter_fleet.runner.usage.repository import IReadUsageRepository

_log = get_logger("winter_fleet.runner.loop")


class SpendCeilingConfig(Protocol):
    @property
    def runner_ceiling_usd(self) -> float | None: ...
    @property
    def runner_ceiling_window_hours(self) -> float: ...
    @property
    def runner_name(self) -> str: ...


class SpendCeilingStores(Protocol):
    @property
    def pause(self) -> IReadPauseRepository: ...
    @property
    def usage(self) -> IReadUsageRepository: ...


class IEngagePause(Protocol):
    def engage(self, *, by: str, reason: str) -> None: ...


class SpendCeilingContext(Protocol):
    @property
    def config(self) -> SpendCeilingConfig: ...
    @property
    def stores(self) -> SpendCeilingStores: ...
    @property
    def clock(self) -> IClock: ...
    @property
    def pause(self) -> IEngagePause: ...


@dataclass(frozen=True)
class SpendCeilingCheck:
    ctx: SpendCeilingContext

    def run(self) -> None:
        """Engage the local pause brake once this runner's rolling-window spend reaches
        ``cost.runner_ceiling_usd``; absent, there is no ceiling. Engages exactly once and
        never lifts — only a conscious clear does (tests/unit/runner/test_paused.py)."""
        ctx = self.ctx
        cap = ctx.config.runner_ceiling_usd
        if cap is None:
            return
        if ctx.stores.pause.local_paused():
            return  # already engaged — engage-once; `winter runner start` is the only clear
        now = ctx.clock.now()
        window_hours = ctx.config.runner_ceiling_window_hours
        totals = ctx.stores.usage.usage_since(now - timedelta(hours=window_hours))
        if not totals.reaches(cap):
            return
        reason = spend_ceiling_reason(cap=cap, window_hours=window_hours, spend=totals.figure)
        _log.warning(
            f"runner locally paused — {reason}",
            runner_name=ctx.config.runner_name,
            ceiling_usd=cap,
            spend_usd=totals.spend_usd,
            window_hours=window_hours,
            cost_partial=totals.cost_partial,
            estimated_cost_usd=totals.estimated_cost_usd,
        )
        ctx.pause.engage(by="runner-ceiling", reason=reason)
