"""A runner child's registered loop-context factory and stepper: what they hold, and who closes them."""

from __future__ import annotations

import dataclasses
import gc
import weakref
from pathlib import Path

import pytest

from tests.support.runner_fakes import FIXTURE_RUNNER_ID, FakeHub, migrated_store_at
from tests.support.standalone import hosted_app, open_standalone_of, standalone_child
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.loop_wiring import LoopContextFactory, RunnerStepper


def _config(tmp_path: Path) -> RunnerConfig:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    migrated_store_at(config.db_url)
    return config


def _build_and_forget(
    factory: LoopContextFactory, config: RunnerConfig, sets: HarnessSets
) -> list[weakref.ReferenceType[object]]:
    hub, selected = FakeHub(), dataclasses.replace(sets.current)
    ctx = factory.build(config, hub, harness_set=selected)
    assert ctx.token_identity is hub
    return [weakref.ref(ctx), weakref.ref(hub), weakref.ref(selected)]


def test_no_operation_value_outlives_its_build_in_the_factory_or_the_runner_graph(tmp_path: Path) -> None:
    config = _config(tmp_path)
    with standalone_child(config) as child:
        factory = child.resolver.get(LoopContextFactory)
        sets = child.resolver.get(HarnessSets)

        built = [*_build_and_forget(factory, config, sets), *_build_and_forget(factory, config, sets)]
        gc.collect()

        assert child.resolver.get(LoopContextFactory) is factory
        assert [held() for held in built] == [None] * len(built)


def test_the_runner_child_closes_its_stepper(tmp_path: Path) -> None:
    opened = open_standalone_of(_config(tmp_path))
    try:
        (child,) = opened.children
        stepper = child.resolver.get(RunnerStepper)
    finally:
        opened.close()

    with pytest.raises(RuntimeError, match="closed"):
        stepper.tick_once()


def test_the_app_serves_the_stepper_its_runner_child_registers(tmp_path: Path) -> None:
    hosted = hosted_app(_config(tmp_path))
    try:
        (live,) = hosted.runners.live()
        assert live.child is not None
        assert hosted.steppers == (live.child.resolver.get(RunnerStepper),)
    finally:
        hosted.close()
