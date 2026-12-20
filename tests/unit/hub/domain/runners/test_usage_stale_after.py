"""The subscription usage staleness threshold read through the hub's live config: a rosterless reading reads stale
past the configured threshold, not a constant."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.runners.registration import (
    ExternalSubscriptionUsageWindow,
    PerSubscriptionUsageView,
    SubscriptionUsageSample,
)
from winter_fleet.hub.settings.wiring import boot_config_source, live_usage_stale_after

_NOW = datetime(2026, 2, 1, 12, tzinfo=UTC)


def _sample(sampled_at: datetime) -> SubscriptionUsageSample:
    window = ExternalSubscriptionUsageWindow(
        window="5h", utilization_pct=10.0, resets_at=_NOW + timedelta(hours=1), window_seconds=18000
    )
    return SubscriptionUsageSample(slug="anthropic", name="Anthropic", sampled_at=sampled_at, windows=(window,))


def _stale_after(tmp_path: Path, **overrides: int) -> timedelta:
    boot = replace(HubConfig(root=tmp_path, db_url=HubConfig.default_db_url(tmp_path)), **overrides)
    return live_usage_stale_after(boot_config_source(boot)).threshold()


def _fresh(age: timedelta, stale_after: timedelta) -> bool:
    views = PerSubscriptionUsageView.over((_sample(_NOW - age),), (), None, now=_NOW, stale_after=stale_after)
    return bool(views)


@pytest.mark.parametrize(("age", "fresh"), [(timedelta(minutes=14), True), (timedelta(minutes=16), False)])
def test_with_the_key_unset_a_reading_reads_fresh_within_fifteen_minutes(
    tmp_path: Path, age: timedelta, fresh: bool
) -> None:
    assert _fresh(age, _stale_after(tmp_path)) is fresh


def test_staleness_is_judged_against_the_configured_threshold_not_a_constant(tmp_path: Path) -> None:
    stale_after = _stale_after(tmp_path, runner_usage_stale_after_seconds=3600)

    assert _fresh(timedelta(minutes=59), stale_after)
    assert not _fresh(timedelta(minutes=61), stale_after)
