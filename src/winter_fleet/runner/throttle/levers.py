"""The operator-configured levers — pace, utilization line, budget, and schedule, each a pure function of its readings.

A lever takes its settings, the newest sample (with its subscription's interval) or the host's zone, and ``now``; it
never reads a store, the clock, or another lever. The answer keeps the judged reading apart from the setting: the
reading alone rides registration, and the setting only the runner's own surfaces."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Literal, Protocol

from winter_fleet.foundation.declared_lever import DeclaredLever
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.subscriptions.subscription_sampler import ExternalSubscriptionUsageWindow
from winter_fleet.runner.throttle.settings import (
    DAY_NAMES,
    MINUTES_PER_DAY,
    BudgetSettings,
    PaceSettings,
    ScheduleSettings,
    Span,
    UtilizationSettings,
)
from winter_fleet.runner.usage.repository import ExternalUsageSampleSummary, UsageTotals

__all__ = [
    "FRESH_SAMPLE_INTERVALS",
    "LeverAnswer",
    "LeverSubscription",
    "budget_answer",
    "pace_answer",
    "schedule_answer",
    "utilization_answer",
]

#: A sample is fresh while it is younger than this many of its subscription's sampling intervals.
FRESH_SAMPLE_INTERVALS = 3

#: How many days ahead the schedule looks for the start of its next span.
_SCHEDULE_LOOKAHEAD_DAYS = 8

#: What joins the ends of a span or a run of days in the setting's words.
_DASH = "\N{EN DASH}"


class LeverSubscription(Protocol):
    """The subscription a runner's usage levers read: its slug and how often it is sampled."""

    @property
    def slug(self) -> str: ...
    @property
    def sample_interval_seconds(self) -> int: ...


@domain_model
@dataclass(frozen=True)
class LeverAnswer:
    """One lever's answer: whether it ``admits``, the ``reading`` it judged (figures only), the ``setting`` in the
    operator's words, the ``in_force`` part of the setting it judged by when that differs from the setting as
    configured, and ``until`` — the instant the same readings expect it to admit — when one can be known."""

    lever: Literal[DeclaredLever.PACE, DeclaredLever.UTILIZATION, DeclaredLever.BUDGET, DeclaredLever.SCHEDULE]
    admits: bool
    reading: str
    setting: str
    in_force: str | None = None
    until: datetime | None = None


def pace_answer(
    settings: PaceSettings,
    *,
    sample: ExternalUsageSampleSummary | None,
    subscription: LeverSubscription | None,
    now: datetime,
) -> LeverAnswer | None:
    """Whether the spent share of the paced window is within its elapsed share plus the effective lead. A named window
    on the sample's ``unlimited`` list has nothing to pace, and admits, read as ``no limit``; one on its ``not_started``
    list has nothing spent, and admits, read as ``not started``. With no window named, the longest running window is
    paced, and only when none is running does a not-started one admit.
    ``None`` when the runner's subscription is not one the host serves: it spends none, so the lever is left out."""
    if subscription is None:
        return None
    setting = _pace_setting(settings)
    unread = _unread(sample, subscription.slug, subscription.sample_interval_seconds, now)
    if unread is not None:
        return LeverAnswer(DeclaredLever.PACE, False, unread, setting)
    assert sample is not None
    window = _paced_window(settings, sample)
    if window is None:
        if settings.window is not None and settings.window in sample.unlimited:
            return LeverAnswer(DeclaredLever.PACE, True, f"{settings.window}: no limit", setting)
        if settings.window is not None and settings.window in sample.not_started:
            return LeverAnswer(DeclaredLever.PACE, True, _not_started(settings.window), setting)
        if settings.window is None and sample.not_started:
            return LeverAnswer(DeclaredLever.PACE, True, ", ".join(map(_not_started, sample.not_started)), setting)
        return LeverAnswer(DeclaredLever.PACE, False, _not_reported(settings.window), setting)
    if window.resets_at <= now:
        return LeverAnswer(DeclaredLever.PACE, False, _turned_over(window.window), setting)
    spent = window.utilization_pct
    remaining = (window.resets_at - now).total_seconds() / window.window_seconds
    elapsed = min(100.0, max(0.0, 100.0 * (1.0 - remaining)))
    step = None
    for taper in settings.taper:
        if taper.from_pct <= spent:
            step = taper
    lead = settings.lead_pct if step is None else step.lead_pct
    in_force = _pace_lead(lead)
    if step is not None:
        in_force += f" above {step.from_pct:g}%"
    reading = f"{window.window}: {spent:.0f}% spent, {elapsed:.0f}% elapsed"
    if spent <= elapsed + lead:
        return LeverAnswer(DeclaredLever.PACE, True, reading, setting, in_force)
    started = window.resets_at - timedelta(seconds=window.window_seconds)
    until = started + timedelta(seconds=window.window_seconds * min(100.0, spent - lead) / 100.0)
    return LeverAnswer(DeclaredLever.PACE, False, reading, setting, in_force, until)


def utilization_answer(
    settings: UtilizationSettings,
    *,
    sample: ExternalUsageSampleSummary | None,
    subscription: LeverSubscription | None,
    now: datetime,
) -> LeverAnswer | None:
    """Whether every named window (every reported one, running or not started, when none is named) stands under the
    line. A named window on the sample's ``unlimited`` list stands under it, read as ``no limit``; one on its
    ``not_started`` list has nothing spent and stands under it, read as ``not started``; one the sample merely lacks
    says no.
    ``None`` when the runner's subscription is not one the host serves: it spends none, so the lever is left out."""
    if subscription is None:
        return None
    setting = _utilization_setting(settings)
    in_force = f"line {settings.below_pct:g}%"
    unread = _unread(sample, subscription.slug, subscription.sample_interval_seconds, now)
    if unread is not None:
        return LeverAnswer(DeclaredLever.UTILIZATION, False, unread, setting)
    assert sample is not None
    judged: list[ExternalSubscriptionUsageWindow | str] = []
    if settings.windows is None:
        judged = [*sample.windows, *map(_not_started, sample.not_started)]
        if not judged:
            return LeverAnswer(DeclaredLever.UTILIZATION, False, "no window reported", setting)
    else:
        for label in settings.windows:
            found = next((w for w in sample.windows if w.window == label), None)
            if found is not None:
                judged.append(found)
            elif label in sample.unlimited:
                judged.append(f"{label}: no limit")
            elif label in sample.not_started:
                judged.append(_not_started(label))
            else:
                return LeverAnswer(DeclaredLever.UTILIZATION, False, _not_reported(label), setting)
    windows = [w for w in judged if isinstance(w, ExternalSubscriptionUsageWindow)]
    for window in windows:
        if window.resets_at <= now:
            return LeverAnswer(DeclaredLever.UTILIZATION, False, _turned_over(window.window), setting)
    over = [w for w in windows if w.utilization_pct >= settings.below_pct]
    if not over:
        reading = ", ".join(_line_reading(w) for w in judged)
        return LeverAnswer(DeclaredLever.UTILIZATION, True, reading, setting, in_force)
    reading = ", ".join(_line_reading(w) for w in over)
    return LeverAnswer(DeclaredLever.UTILIZATION, False, reading, setting, in_force, min(w.resets_at for w in over))


def _line_reading(judged: ExternalSubscriptionUsageWindow | str) -> str:
    """One judged window's figure, or the reading already given a window with none to judge."""
    if isinstance(judged, str):
        return judged
    return f"{judged.window}: {judged.utilization_pct:.0f}%"


def budget_answer(settings: BudgetSettings, *, spend: UsageTotals) -> LeverAnswer:
    """Whether the spend over the trailing window, the one figure every dollar line reads, is under the budget. No
    ``until``: when enough spend ages out depends on spend this lever does not read."""
    reading = f"{spend.figure.rendered()} of ${settings.usd:.2f} over the trailing {settings.window_hours:g}h"
    return LeverAnswer(
        DeclaredLever.BUDGET,
        spend.spend_usd < settings.usd,
        reading,
        f"${settings.usd:.2f} over {settings.window_hours:g}h",
    )


def schedule_answer(settings: ScheduleSettings, *, zone: tzinfo, now: datetime) -> LeverAnswer:
    """Whether ``now``, on the host's wall clock in ``zone``, falls inside one of the spans; a span belongs to the day
    it starts on."""
    local_today = now.astimezone(zone).date()
    setting = _schedule_setting(settings, now.astimezone(zone).tzname() or "")
    runs = [
        _span_instants(day, span, zone)
        for offset in range(-1, _SCHEDULE_LOOKAHEAD_DAYS)
        for day in (local_today + timedelta(days=offset),)
        if day.weekday() in settings.days
        for span in settings.spans or (Span(0, MINUTES_PER_DAY),)
    ]
    if any(start <= now < end for start, end in runs):
        return LeverAnswer(DeclaredLever.SCHEDULE, True, "inside", setting)
    upcoming = [start for start, _ in runs if start > now]
    return LeverAnswer(DeclaredLever.SCHEDULE, False, "outside", setting, None, min(upcoming, default=None))


def _unread(sample: ExternalUsageSampleSummary | None, slug: str, interval_seconds: int, now: datetime) -> str | None:
    """Why no sample can be read, or ``None`` when ``sample`` is fresh."""
    if sample is None:
        return f"no sample of {slug}"
    if now - sample.sampled_at >= timedelta(seconds=FRESH_SAMPLE_INTERVALS * interval_seconds):
        return f"no fresh sample of {slug} since {sample.sampled_at:%H:%M}Z"
    return None


def _not_reported(label: str | None) -> str:
    return f"window {label} not reported" if label is not None else "no window reported"


def _turned_over(label: str) -> str:
    return f"window {label} has reset since its sample"


def _not_started(label: str) -> str:
    """The reading of a window whose limit applies but whose period has not started."""
    return f"{label}: not started"


def _paced_window(settings: PaceSettings, sample: ExternalUsageSampleSummary) -> ExternalSubscriptionUsageWindow | None:
    if settings.window is not None:
        return next((w for w in sample.windows if w.window == settings.window), None)
    return max(sample.windows, key=lambda w: w.window_seconds, default=None)


def _pace_setting(settings: PaceSettings) -> str:
    words = [
        settings.window if settings.window is not None else "longest window",
        f"{_pace_lead(settings.lead_pct)} points",
    ]
    words.extend(
        f"{_pace_lead(step.lead_pct) if step.lead_pct < 0 else f'{step.lead_pct:g}'} above {step.from_pct:g}%"
        for step in settings.taper
    )
    return ", ".join(words)


def _pace_lead(lead: float) -> str:
    return f"lag {-lead:g}" if lead < 0 else f"lead {lead:g}"


def _utilization_setting(settings: UtilizationSettings) -> str:
    windows = "every window" if settings.windows is None else ", ".join(settings.windows)
    return f"line {settings.below_pct:g}%, {windows}"


def _schedule_setting(settings: ScheduleSettings, zone_name: str) -> str:
    hours = ", ".join(_span_words(s) for s in settings.spans) if settings.spans else "all day"
    return f"{_day_words(settings.days)} {hours} {zone_name}".rstrip()


def _span_words(span: Span) -> str:
    return f"{_clock_words(span.start_minute)}{_DASH}{_clock_words(span.end_minute)}"


def _clock_words(minute: int) -> str:
    return f"{minute // 60 % 24:02d}:{minute % 60:02d}"


def _day_words(days: Sequence[int]) -> str:
    """A run of three or more consecutive days as ``first-last`` (en dash), else the names; ``every day`` for all."""
    ordered = sorted(set(days))
    if len(ordered) == len(DAY_NAMES):
        return "every day"
    runs: list[list[int]] = []
    for day in ordered:
        if runs and runs[-1][-1] == day - 1:
            runs[-1].append(day)
        else:
            runs.append([day])
    words: list[str] = []
    for run in runs:
        if len(run) >= 3:
            words.append(f"{DAY_NAMES[run[0]]}{_DASH}{DAY_NAMES[run[-1]]}")
        else:
            words.extend(DAY_NAMES[d] for d in run)
    return ",".join(words)


def _span_instants(day: date, span: Span, zone: tzinfo) -> tuple[datetime, datetime]:
    """The instants a span starting on ``day`` opens and closes, its wall-clock times read in ``zone``."""
    midnight = datetime(day.year, day.month, day.day)
    end_day = 1 if span.end_minute <= span.start_minute else 0
    start = midnight + timedelta(minutes=span.start_minute)
    end = midnight + timedelta(days=end_day, minutes=span.end_minute)
    return _wall_instant(start, zone), _wall_instant(end, zone)


def _wall_instant(wall: datetime, zone: tzinfo) -> datetime:
    """The instant ``wall`` (naive) is on the clock in ``zone``: a time that occurs twice is its first occurrence, and
    one skipped by a spring-forward change is the first minute that does exist."""
    first = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if first.astimezone(zone).replace(tzinfo=None) == wall:
        return first
    # A skipped wall time: start from the instant under the offset after the change, before the change, and step to
    # the first minute whose wall clock has reached ``wall``.
    candidate = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    while candidate.astimezone(zone).replace(tzinfo=None) < wall:
        candidate += timedelta(minutes=1)
    return candidate
