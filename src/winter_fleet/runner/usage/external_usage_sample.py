"""The external-usage sampling pass — every subscription the host declares, sampled once per cadence on the host,
whichever runners spend it, off any runner's tick.

Directly callable (``bzh:steppable-loop``); ``runner host`` runs it on the host tick's own
:class:`~winter_fleet.runner.loop.periodic_pass_driver.PeriodicPassDriver`, so a sample blocked on the vendor's endpoint
never holds a runner's tick (``bzh:lane-contract`` clause 5)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.fact_payloads import UsageMissed, UsageSampled
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.foundation.usage_windows import UsageWindowEntry, admit_usage_window
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.subscriptions.subscription_sampler import (
    ExternalSubscriptionUsageSnapshot,
    ISubscriptionSampler,
    sample_due,
)
from winter_fleet.runner.transactions import IHostTransactions
from winter_fleet.runner.usage.repository import (
    IReadExternalUsageRepository,
    IWriteExternalUsageAttemptRepository,
    IWriteExternalUsageSampleRepository,
    IWriteHostLaneAppendRepository,
    external_usage_attempt,
)

__all__ = [
    "ExternalUsageAttemptLane",
    "ExternalUsageSamplePass",
    "IAttemptLaneRoster",
    "IAttemptLaneRunner",
    "IEarlySampleTriggers",
    "IExternalUsageAttemptSink",
    "IHostLaneStanding",
    "IRegistrationStanding",
    "IRunnerAttemptRecords",
    "IRunnerEventPublishers",
    "IRunnerRegistration",
    "SampledSubscription",
]

_log = get_logger("winter_fleet.runner.subscriptions")


@dataclass(frozen=True)
class SampledSubscription:
    """One declared subscription with its resolved sampler, ``None`` when its provider binds none."""

    slug: str
    name: str
    sample_interval_seconds: int
    sampler: ISubscriptionSampler | None
    #: The durations its floor runs on, which decide when an early sample is due.
    unconfirmed_grace_seconds: int
    assumed_reset_seconds: int


class IExternalUsageAttemptSink(Protocol):
    """Where one sampling attempt lands — the host chooses the lane on each pass."""

    def record(
        self,
        *,
        slug: str,
        sampled_at: datetime,
        payload: str | None,
        report_kind: str,
        report_payload: str,
        miss_reason: str | None,
    ) -> None:
        """Record the attempt and buffer its report, atomically, on whichever lane the host is on."""
        ...


class IEarlySampleTriggers(Protocol):
    """Which subscriptions are due a sample ahead of their cadence — what their exhaustion asks of the pass."""

    def due_early(self, last_attempt_at_by_slug: Mapping[str, datetime | None], *, now: datetime) -> frozenset[str]:
        """The slugs of ``last_attempt_at_by_slug`` that should be sampled now although their cadence has not come
        round, each given its newest attempt (a miss included). Each early sample fires once: the attempt it records
        is then the newest."""
        ...


class IRegistrationStanding(Protocol):
    """One reading of the host's registration: whether it holds a host token."""

    def registered(self) -> bool: ...


class IHostLaneStanding(Protocol):
    """The host registration's latest outcome, read afresh on every attempt."""

    def current(self) -> IRegistrationStanding: ...


class IRunnerRegistration(Protocol):
    """A runner's identity holder, read only for whether its identity row exists yet."""

    def current(self) -> object | None: ...


class IAttemptLaneRunner(Protocol):
    """One runner of the host, as the attempt lane reaches it: its id and its identity."""

    @property
    def runner_id(self) -> str: ...

    @property
    def identity(self) -> IRunnerRegistration: ...


class IRunnerAttemptRecords(Protocol):
    """Each of the host's runners' runner-bound attempt handle, from that runner's own scope."""

    def of(self, runner_id: str) -> IWriteExternalUsageAttemptRepository | None:
        """The handle of the runner ``runner_id`` names; ``None`` for one the host holds no open scope of."""
        ...


class IRunnerEventPublishers(Protocol):
    """Each of the host's runners' event publisher, from that runner's own scope."""

    def of(self, runner_id: str) -> IRunnerEventPublisher | None:
        """The publisher of the runner ``runner_id`` names; ``None`` for one the host holds no open scope of, or on a
        host with no broker."""
        ...


class IAttemptLaneRoster(Protocol):
    """The host's runners as they stand at each read."""

    def current(self) -> Sequence[IAttemptLaneRunner]: ...


class ExternalUsageAttemptLane:
    """Where the host's sampling pass records an attempt: a registered host's own lane — one holding a host token —
    else the attempt handle and event publisher of its first runner whose identity row exists and whose scope is open:
    a runner-scoped row names a registered runner (``runner:rows-name-registered-runner``). With no such runner the
    attempt is not recorded until a runner registers."""

    def __init__(
        self,
        host_lane: IWriteHostLaneAppendRepository,
        runners: Callable[[], Sequence[IAttemptLaneRunner]],
        *,
        samples: IWriteExternalUsageSampleRepository,
        transactions: IHostTransactions,
        attempts: IRunnerAttemptRecords,
        events: IRunnerEventPublishers,
        registration: IHostLaneStanding,
    ) -> None:
        self._host_lane = host_lane
        self._samples = samples
        self._transactions = transactions
        self._runners = runners
        self._attempts = attempts
        self._events = events
        self._registration = registration

    def record(
        self,
        *,
        slug: str,
        sampled_at: datetime,
        payload: str | None,
        report_kind: str,
        report_payload: str,
        miss_reason: str | None,
    ) -> None:
        if self._registration.current().registered():
            # The attempt row and its host-lane report commit together, as the runner lane's do.
            with self._transactions.begin() as unit:
                self._samples.record_attempt_sample(
                    slug=slug, sampled_at=sampled_at, payload=payload, miss_reason=miss_reason, transaction=unit
                )
                self._host_lane.enqueue_host_report(
                    kind=report_kind, payload=report_payload, created_at=sampled_at, transaction=unit
                )
            return
        reporter, records = next(
            (
                (runner, records)
                for runner in self._runners()
                if runner.identity.current() is not None
                and (records := self._attempts.of(runner.runner_id)) is not None
            ),
            (None, None),
        )
        if reporter is None or records is None:
            _log.warning("external usage attempt not recorded: no runner of the host has registered", slug=slug)
            return
        seq = records.record_external_usage_attempt(
            slug=slug,
            sampled_at=sampled_at,
            payload=payload,
            report_kind=report_kind,
            report_payload=report_payload,
            miss_reason=miss_reason,
        )
        events = self._events.of(reporter.runner_id)
        if seq is not None and events is not None:
            events.publish_fact_changed(seq=seq, kind=report_kind, chunk_id=None, lease_id=None)


_attempt_lane_conforms: type[IExternalUsageAttemptSink] = ExternalUsageAttemptLane


class ExternalUsageSamplePass:
    """Per slug, in order: due check on the newest attempt — its cadence, or an early trigger — sample, record. A
    sampler a provider binds none of leaves the slug declared and unsampled, with no attempt row. One slug's failure
    never skips the next."""

    def __init__(
        self,
        *,
        subscriptions: Sequence[SampledSubscription],
        attempts: IReadExternalUsageRepository,
        early: IEarlySampleTriggers,
        sink: IExternalUsageAttemptSink,
        clock: IClock,
    ) -> None:
        self._subscriptions = tuple(subscriptions)
        self._attempts = attempts
        self._early = early
        self._sink = sink
        self._clock = clock

    @property
    def subscriptions(self) -> tuple[SampledSubscription, ...]:
        return self._subscriptions

    def run(self) -> None:
        """One pass over every declared subscription that is due, decided from one read of every anchor before any
        sample is taken."""
        bound = [subscription for subscription in self._subscriptions if subscription.sampler is not None]
        if not bound:
            return
        try:
            due = self._due(bound)
        except Exception as exc:  # the pass's own reads failed: nothing is sampled this pass
            _log.warning("external subscription usage sample pass failed", detail=str(exc))
            return
        for subscription in bound:
            if subscription.slug not in due:
                continue
            try:
                self._sample_one(subscription)
            except Exception as exc:  # second line of defense — the sampler contract already promises this
                _log.warning("external subscription usage sample pass failed", slug=subscription.slug, detail=str(exc))

    def _due(self, bound: Sequence[SampledSubscription]) -> frozenset[str]:
        """The bound slugs due now — by cadence on their newest attempt, else by an early trigger."""
        attempts = self._attempts.latest_external_usage_attempts_by_slug([s.slug for s in bound])
        anchors = {s.slug: (a.sampled_at if (a := attempts.get(s.slug)) is not None else None) for s in bound}
        now = self._clock.now()
        cadence = {s.slug for s in bound if sample_due(anchors[s.slug], now, s.sample_interval_seconds)}
        rest = {slug: anchor for slug, anchor in anchors.items() if slug not in cadence}
        early = self._early.due_early(rest, now=now) if rest else frozenset[str]()
        return frozenset(cadence) | early

    def _sample_one(self, subscription: SampledSubscription) -> None:
        sampler = subscription.sampler
        if sampler is None:
            return
        attempt = external_usage_attempt(sampler.sample(), slug=subscription.slug, at=self._clock.now())
        result = attempt.result
        if isinstance(result, SampleMissReason):
            payload = None
            report_payload = json.dumps(_miss_payload(subscription, result, missed_at=attempt.sampled_at))
        else:
            sampled = _sampled_payload(subscription, result)
            report_payload = json.dumps(sampled)
            # The no-limit and not-started labels stay on the host: the levers read them from the stored attempt, and
            # the hub's report keeps its shape.
            host_only: dict[str, object] = {}
            if result.unlimited:
                host_only["unlimited"] = list(result.unlimited)
            if result.not_started:
                host_only["not_started"] = list(result.not_started)
            payload = json.dumps({**sampled, **host_only}) if host_only else report_payload
        self._sink.record(
            slug=attempt.slug,
            sampled_at=attempt.sampled_at,
            payload=payload,
            report_kind=attempt.report_kind,
            report_payload=report_payload,
            miss_reason=attempt.miss_reason.value if attempt.miss_reason is not None else None,
        )


def _miss_payload(
    subscription: SampledSubscription, reason: SampleMissReason, *, missed_at: datetime
) -> dict[str, object]:
    """The stable JSON shape for a sampler miss — exactly ``{slug, name, missed_at, reason}``, the reason only: never
    a token, a refresh token, or a path crosses on a miss."""
    return asdict(
        UsageMissed(slug=subscription.slug, name=subscription.name, missed_at=iso_utc(missed_at), reason=reason.value)
    )


def _sampled_payload(
    subscription: SampledSubscription, snapshot: ExternalSubscriptionUsageSnapshot
) -> dict[str, object]:
    """The stable JSON shape for a sampled snapshot, shared by the stored ``payload`` (which adds any ``unlimited`` and
    ``not_started`` labels) and the outbound report. ``slug`` and ``name`` are the declared subscription's;
    ``fingerprint`` is its account's one-way identity or ``null``. A window the hub's fact model would refuse is
    dropped here, so both carry the same complete windows."""
    windows: list[UsageWindowEntry] = []
    for window in snapshot.windows:
        admitted = admit_usage_window(asdict(window))
        if isinstance(admitted, str):
            _log.warning(
                "dropped malformed external usage window", slug=subscription.slug, window=window.window, reason=admitted
            )
            continue
        windows.append(admitted.stored)
    return asdict(
        UsageSampled(
            slug=subscription.slug,
            name=subscription.name,
            sampled_at=iso_utc(snapshot.sampled_at),
            windows=windows,
            fingerprint=snapshot.fingerprint,
        )
    )
