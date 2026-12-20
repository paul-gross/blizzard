"""The runner offline cutoff read through the hub's live config: with the key unset, a runner and a host read online
up to five minutes after their last contact and offline past it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.runners.host import Host
from winter_fleet.hub.domain.runners.registration import RunnerLiveness, RunnerRegistration
from winter_fleet.hub.settings.wiring import boot_config_source, live_offline_cutoff

_SEEN = datetime(2026, 2, 1, tzinfo=UTC)
_RUNNER = RunnerRegistration(
    runner_id="rn_a",
    name="a",
    workspace_id="ws-a",
    added_at=_SEEN,
    hub_paused=False,
    registered_at=_SEEN,
    last_seen_at=_SEEN,
)
_HOST = Host(host_id="hs_a", name="box", added_at=_SEEN, registered_at=_SEEN, last_seen_at=_SEEN)


def _cutoff(tmp_path: Path, **overrides: int) -> timedelta:
    boot = replace(HubConfig(root=tmp_path, db_url=HubConfig.default_db_url(tmp_path)), **overrides)
    return live_offline_cutoff(boot_config_source(boot)).threshold()


@pytest.mark.parametrize(
    ("since", "online"), [(timedelta(minutes=4, seconds=59), True), (timedelta(minutes=5, seconds=1), False)]
)
def test_with_the_key_unset_a_runner_and_a_host_read_online_within_five_minutes(
    tmp_path: Path, since: timedelta, online: bool
) -> None:
    threshold = _cutoff(tmp_path)

    assert RunnerLiveness.of(_RUNNER, now=_SEEN + since, threshold=threshold).online is online
    assert _HOST.online(now=_SEEN + since, threshold=threshold) is online


def test_liveness_is_judged_against_the_configured_cutoff_not_a_constant(tmp_path: Path) -> None:
    threshold = _cutoff(tmp_path, runner_offline_after_seconds=14400)

    assert RunnerLiveness.of(_RUNNER, now=_SEEN + timedelta(hours=3, minutes=59), threshold=threshold).online
    assert not RunnerLiveness.of(_RUNNER, now=_SEEN + timedelta(hours=4, minutes=1), threshold=threshold).online
