"""The throttle gate — may this runner start? asked before every claim and every process start.

The breakers answer first and a tripped one ends the question; the throttles govern only a runner no breaker holds.
:class:`GateVerdict` decides by value over the throttles' answers; :class:`ThrottleGate` gathers their readings fresh on
every ask, so a limit a neighbour marked a moment earlier is seen at once."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.subscriptions.subscription_sampler import SAMPLED_PROVIDERS
from winter_fleet.runner.throttle.floor import FloorAnswer, FloorTiming, floor_answer
from winter_fleet.runner.throttle.levers import (
    LeverAnswer,
    budget_answer,
    pace_answer,
    schedule_answer,
    utilization_answer,
)
from winter_fleet.runner.throttle.pause import RunnerBrakes
from winter_fleet.runner.throttle.settings import ThrottleSettings
from winter_fleet.runner.throttle.usage_limits import (
    IReadRunnerUsageLimitRepository,
    IReadSubscriptionUsageLimitRepository,
    UsageLimitMark,
)
from winter_fleet.runner.usage.repository import (
    ExternalUsageSampleSummary,
    IReadExternalUsageRepository,
    IReadUsageRepository,
)

__all__ = [
    "ClaimsAnswer",
    "GateConfig",
    "GateContext",
    "GateHostStores",
    "GateReadContext",
    "GateStores",
    "GateSubscription",
    "GateVerdict",
    "StartKind",
    "ThrottleGate",
    "floor_from_mark",
    "floor_from_sample",
    "subscription_floor",
]


class StartKind(StrEnum):
    """What a start is: a fresh lease for a node-step, a continuation of a step already begun, or a zero-budget mint
    that exists only to escalate a chunk and so answers to the breakers alone."""

    STEP = "step"
    SHELL = "shell"
    CONTINUATION = "continuation"
    ESCALATION = "escalation"


@domain_model
@dataclass(frozen=True)
class GateVerdict:
    """The throttles' answers together — the subscription floor's, and every configured lever's in gate order (pace,
    utilization, budget, schedule). A claim and a step need every one of them to say yes."""

    floor: FloorAnswer
    levers: tuple[LeverAnswer, ...] = ()

    @property
    def admits_claim(self) -> bool:
        """FILL may peek and claim."""
        return self._admits_start()

    @property
    def admits_step(self) -> bool:
        """A fresh lease may be minted for a node-step."""
        return self._admits_start()

    def _admits_start(self) -> bool:
        return self.floor.admits and all(lever.admits for lever in self.levers)

    @property
    def admits_continuation(self) -> bool:
        """A step already begun may continue — the floor alone decides, since a start against an exhausted
        subscription meets the wall whatever kind of start it is."""
        return self.floor.admits

    @property
    def declining(self) -> tuple[FloorAnswer | LeverAnswer, ...]:
        """Every answer saying no, the floor's first and then the levers' in gate order."""
        return self._declining()

    def _declining(self) -> tuple[FloorAnswer | LeverAnswer, ...]:
        floor = () if self.floor.admits else (self.floor,)
        return (*floor, *(lever for lever in self.levers if not lever.admits))

    def admits(self, start: StartKind) -> bool:
        """Whether ``start`` may proceed; shell and escalation starts require no model quota."""
        if start is StartKind.STEP:
            return self.admits_step
        if start is StartKind.CONTINUATION:
            return self.admits_continuation
        return True


@domain_model
@dataclass(frozen=True)
class ClaimsAnswer:
    """FILL's one answer: the brakes it was asked with, and the verdict when no brake already refused claims."""

    brakes: RunnerBrakes
    verdict: GateVerdict | None

    @property
    def braked(self) -> bool:
        """A brake refuses new claims; the throttles were not asked."""
        return self.brakes.blocks_claims

    @property
    def declining(self) -> GateVerdict | None:
        """The verdict, when it declines a claim."""
        return self._declining()

    def _declining(self) -> GateVerdict | None:
        if self.verdict is None or self.verdict.admits_claim:
            return None
        return self.verdict

    @property
    def held_back(self) -> bool:
        """A brake or the gate keeps this runner from claiming."""
        return self._held_back()

    def _held_back(self) -> bool:
        return self.braked or self.declining is not None


class GateSubscription(Protocol):
    """One declared subscription, as the gate reads it."""

    @property
    def slug(self) -> str: ...
    @property
    def provider(self) -> str: ...
    @property
    def sample_interval_seconds(self) -> int: ...
    @property
    def unconfirmed_grace_seconds(self) -> int: ...
    @property
    def assumed_reset_seconds(self) -> int: ...


class GateConfig(Protocol):
    @property
    def subscription(self) -> str | None: ...
    @property
    def throttle(self) -> ThrottleSettings | None: ...
    @property
    def host_zone(self) -> tzinfo: ...


class GateStores(Protocol):
    @property
    def usage_limits(self) -> IReadRunnerUsageLimitRepository: ...
    @property
    def usage(self) -> IReadUsageRepository: ...


class GateHostStores(Protocol):
    @property
    def external_usage(self) -> IReadExternalUsageRepository: ...
    @property
    def usage_limits(self) -> IReadSubscriptionUsageLimitRepository: ...


class GateContext(Protocol):
    """What the gate reads: the subscription the runner spends, its marks, clears and samples, and the clock."""

    @property
    def stores(self) -> GateStores: ...
    @property
    def host_stores(self) -> GateHostStores: ...
    @property
    def config(self) -> GateConfig: ...
    @property
    def clock(self) -> IClock: ...
    @property
    def subscriptions(self) -> Sequence[GateSubscription]: ...


@dataclass(frozen=True)
class GateReadContext:
    """The status reader's narrow, runner-scoped assembly of the gate's existing seams."""

    stores: GateStores
    host_stores: GateHostStores
    config: GateConfig
    clock: IClock
    subscriptions: Sequence[GateSubscription]


@dataclass(frozen=True)
class ThrottleGate:
    """Gathers the throttles' readings and asks for the verdict — nothing cached across asks."""

    ctx: GateContext

    def verdict(self) -> GateVerdict:
        """The throttles' verdict as the readings stand now."""
        ctx = self.ctx
        now = ctx.clock.now()
        slug = ctx.config.subscription
        subscription = next((s for s in ctx.subscriptions if s.slug == slug), None) if slug is not None else None
        # One read of the newest sample, handed to the floor and to every lever that reads it.
        sample = self._newest_sample(subscription)
        return GateVerdict(floor=self._floor(now, sample), levers=self._levers(now, sample, subscription))

    def floor_verdict(self) -> GateVerdict:
        """The verdict with the floor alone, for a start that continues a step already begun: no lever is read."""
        return GateVerdict(floor=self.floor())

    def claims(self, brakes: RunnerBrakes) -> ClaimsAnswer:
        """FILL's ask: ``brakes``' refusal, else the verdict. A braked runner's throttles are never read."""
        if brakes.blocks_claims:
            return ClaimsAnswer(brakes=brakes, verdict=None)
        return ClaimsAnswer(brakes=brakes, verdict=self.verdict())

    def floor(self) -> FloorAnswer:
        """The runner's floor: its subscription's, or its own when it names none."""
        ctx = self.ctx
        slug = ctx.config.subscription
        subscription = next((s for s in ctx.subscriptions if s.slug == slug), None) if slug is not None else None
        return self._floor(ctx.clock.now(), self._newest_sample(subscription))

    def _newest_sample(self, subscription: GateSubscription | None) -> ExternalUsageSampleSummary | None:
        if subscription is None or subscription.provider not in SAMPLED_PROVIDERS:
            return None
        return self.ctx.host_stores.external_usage.latest_external_usage_samples_by_slug((subscription.slug,)).get(
            subscription.slug
        )

    def _levers(
        self, now: datetime, sample: ExternalUsageSampleSummary | None, subscription: GateSubscription | None
    ) -> tuple[LeverAnswer, ...]:
        ctx = self.ctx
        settings = ctx.config.throttle
        if settings is None:
            return ()
        usage_levers = (
            pace_answer(settings.pace, sample=sample, subscription=subscription, now=now) if settings.pace else None,
            utilization_answer(settings.utilization, sample=sample, subscription=subscription, now=now)
            if settings.utilization
            else None,
        )
        # An exempt lever answers None and is left out of the verdict.
        answers = [answer for answer in usage_levers if answer is not None]
        if settings.budget is not None:
            window = timedelta(hours=settings.budget.window_hours)
            answers.append(budget_answer(settings.budget, spend=ctx.stores.usage.usage_since(now - window)))
        if settings.schedule is not None:
            answers.append(schedule_answer(settings.schedule, zone=ctx.config.host_zone, now=now))
        return tuple(answers)

    def _floor(self, now: datetime, sample: ExternalUsageSampleSummary | None) -> FloorAnswer:
        ctx = self.ctx
        slug = ctx.config.subscription
        if slug is None:
            runner = ctx.stores.usage_limits
            return floor_answer(
                slug=None,
                sampled=False,
                mark=runner.latest_usage_limit_mark(),
                sample=None,
                clear=runner.latest_floor_clear(),
                now=now,
                timing=FloorTiming(),
            )
        subscription = next((s for s in ctx.subscriptions if s.slug == slug), None)
        sampled = subscription is not None and subscription.provider in SAMPLED_PROVIDERS
        return floor_from_sample(
            slug,
            sampled=sampled,
            sample=sample,
            usage_limits=ctx.host_stores.usage_limits,
            external_usage=ctx.host_stores.external_usage,
            now=now,
            timing=FloorTiming.of(subscription),
        )


def subscription_floor(
    slug: str,
    *,
    sampled: bool,
    usage_limits: IReadSubscriptionUsageLimitRepository,
    external_usage: IReadExternalUsageRepository,
    now: datetime,
    timing: FloorTiming,
) -> FloorAnswer:
    """``slug``'s floor at ``now``, read fresh: its newest mark, newest sample and newest clear — and, when a sample
    came after the clear, the sample standing at the clear, whose exhausted windows the clear set aside."""
    sample = external_usage.latest_external_usage_samples_by_slug((slug,)).get(slug) if sampled else None
    return floor_from_sample(
        slug,
        sampled=sampled,
        sample=sample,
        usage_limits=usage_limits,
        external_usage=external_usage,
        now=now,
        timing=timing,
    )


def floor_from_sample(
    slug: str,
    *,
    sampled: bool,
    sample: ExternalUsageSampleSummary | None,
    usage_limits: IReadSubscriptionUsageLimitRepository,
    external_usage: IReadExternalUsageRepository,
    now: datetime,
    timing: FloorTiming,
) -> FloorAnswer:
    """:func:`subscription_floor` over a ``sample`` the caller already read."""
    return floor_from_mark(
        slug,
        sampled=sampled,
        mark=usage_limits.latest_usage_limit_mark(slug),
        sample=sample,
        usage_limits=usage_limits,
        external_usage=external_usage,
        now=now,
        timing=timing,
    )


def floor_from_mark(
    slug: str,
    *,
    sampled: bool,
    mark: UsageLimitMark | None,
    sample: ExternalUsageSampleSummary | None,
    usage_limits: IReadSubscriptionUsageLimitRepository,
    external_usage: IReadExternalUsageRepository,
    now: datetime,
    timing: FloorTiming,
) -> FloorAnswer:
    """The floor over an already loaded mark and sample."""
    clear = usage_limits.latest_floor_clear(slug)
    clear_sample = None
    if clear is not None and sample is not None and sample.sampled_at > clear.cleared_at:
        clear_sample = external_usage.external_usage_sample_at(slug, clear.cleared_at)
    return floor_answer(
        slug=slug,
        sampled=sampled,
        mark=mark,
        sample=sample,
        clear=clear,
        clear_sample=clear_sample,
        now=now,
        timing=timing,
    )
