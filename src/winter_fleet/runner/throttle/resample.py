"""The floor's early samples — a subscription's exhaustion asking the sampling pass not to wait out its cadence.

A fresh mark asks for a sample at once, so the board's usage catches up with what a harness just found; a hold whose
expected reset has passed asks for one so the floor is confirmed open without waiting for the next scheduled sample.
Either fires once: the attempt it records, a miss included, is then the newest."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from winter_fleet.runner.throttle.floor import FloorHold, FloorTiming, floor_answer
from winter_fleet.runner.throttle.usage_limits import IReadSubscriptionUsageLimitRepository, UsageLimitMark
from winter_fleet.runner.usage.external_usage_sample import IEarlySampleTriggers
from winter_fleet.runner.usage.repository import IReadExternalUsageRepository

__all__ = ["FloorResampleTriggers", "early_sample_due"]


def early_sample_due(
    mark: UsageLimitMark | None, hold: FloorHold | None, *, last_attempt_at: datetime | None, now: datetime
) -> bool:
    """Whether a fresh mark or a passed hold reset asks for an early sample."""
    if mark is not None and (last_attempt_at is None or mark.marked_at > last_attempt_at):
        return True
    if hold is None or hold.expected_reset > now:
        return False
    return last_attempt_at is None or last_attempt_at < hold.expected_reset


@dataclass(frozen=True)
class FloorResampleTriggers:
    """A slug is due early when its newest mark is newer than its newest attempt, or when its standing hold's expected
    reset has passed with no attempt since — each fact read once for all the slugs the pass samples."""

    usage_limits: IReadSubscriptionUsageLimitRepository
    external_usage: IReadExternalUsageRepository
    #: Each sampled slug's floor durations; a slug absent from it runs on the defaults.
    timings: Mapping[str, FloorTiming]

    def due_early(self, last_attempt_at_by_slug: Mapping[str, datetime | None], *, now: datetime) -> frozenset[str]:
        slugs = list(last_attempt_at_by_slug)
        marks = self.usage_limits.latest_usage_limit_marks_by_slug(slugs)
        due = {
            slug
            for slug, last in last_attempt_at_by_slug.items()
            if early_sample_due(marks.get(slug), None, last_attempt_at=last, now=now)
        }
        rest = [slug for slug in slugs if slug not in due]
        if not rest:
            return frozenset(due)
        samples = self.external_usage.latest_external_usage_samples_by_slug(rest)
        clears = self.usage_limits.latest_floor_clears_by_slug(rest)
        # The sample standing at the clear, for a slug sampled since its clear — the windows the clear set aside.
        clear_samples = self.external_usage.external_usage_samples_at_by_slug(
            {
                slug: clear.cleared_at
                for slug in rest
                if (clear := clears.get(slug)) is not None
                and (sample := samples.get(slug)) is not None
                and sample.sampled_at > clear.cleared_at
            }
        )
        for slug in rest:
            mark = marks.get(slug)
            floor = floor_answer(
                slug=slug,
                sampled=True,
                mark=mark,
                sample=samples.get(slug),
                clear=clears.get(slug),
                clear_sample=clear_samples.get(slug),
                now=now,
                timing=self.timings.get(slug, FloorTiming()),
            )
            if early_sample_due(mark, floor.hold, last_attempt_at=last_attempt_at_by_slug[slug], now=now):
                due.add(slug)
        return frozenset(due)


_floor_resample_triggers_conforms: type[IEarlySampleTriggers] = FloorResampleTriggers
