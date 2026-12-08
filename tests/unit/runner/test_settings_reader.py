"""A runner's settings rows name its own file entry, and an apply judges it against what the host then serves."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from blizzard.foundation.clock import FixedClock
from blizzard.foundation.config_keys import Lifetime
from blizzard.runner.config_keys import HOST_REGISTRY
from blizzard.runner.host_config import HostConfig, RunnerEntry
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.settings.apply import ApplyRefusal, HeldHostState, HeldRunner, HostSettingsPlan
from blizzard.runner.settings.authoring import HostSettingsApplication
from blizzard.runner.settings.ports import (
    ApplyBy,
    IApplyHostSettings,
    IReadHostSettings,
    PreparedApply,
    SettingsSnapshot,
)
from blizzard.runner.settings_reader import HostApplyJudge, RunnerEntriesJudge


def test_the_judge_shows_its_entrys_identity_beside_the_immutable_keys(tmp_path: Path) -> None:
    judge = RunnerEntriesJudge(HostConfig(root=tmp_path, db_url="sqlite://"), RunnerEntry(name="held", id="runner-1"))

    settings = judge.effective(SettingsSnapshot(1, {}))

    assert (settings["id"].lifetime, settings["id"].identity_value) == (Lifetime.IMMUTABLE, "runner-1")
    assert settings["name"].identity_value == "held"


class _WithdrawingUnit:
    """Reads ``served`` as the apply's unit does, then withdraws every runner before judging each runner write."""

    def __init__(self, served: dict[str, RunnerEntry]) -> None:
        self._served = served

    def apply(
        self,
        runners: Sequence[str],
        prepare: Callable[[HeldHostState], PreparedApply],
        *,
        by: ApplyBy,
        dry_run: bool,
    ) -> HostSettingsPlan:
        held = tuple(
            HeldRunner(runner_id, SettingsSnapshot(1, {})) for runner_id in runners if runner_id in self._served
        )
        prepared = prepare(HeldHostState(host=SettingsSnapshot(1, {}), runners=held))
        self._served.clear()
        for write in prepared.plan.runners:
            prepared.validate_runner[write.runner_id]({})
        return prepared.plan

    def held(self) -> HeldHostState:
        raise NotImplementedError


def test_a_runner_withdrawn_before_it_is_judged_is_refused_by_name(tmp_path: Path) -> None:
    served = {"runner-1": RunnerEntry(name="held", id="runner-1")}
    host = HostSettingsReader(HostConfig(root=tmp_path, db_url="sqlite://"), cast(IReadHostSettings, object()))
    unit: IApplyHostSettings = _WithdrawingUnit(served)
    application = HostSettingsApplication(
        unit, HostApplyJudge(host, lambda: served), HOST_REGISTRY, FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    )

    with pytest.raises(ApplyRefusal) as refused:
        application.apply({"runner": [{"id": "runner-1", "agents": 3}]}, actor="test", dry_run=False)

    assert (refused.value.code, refused.value.key) == ("runner_unknown", "id")
    assert (refused.value.record_kind, refused.value.record_key) == ("runner", "runner-1")
