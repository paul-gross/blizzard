"""Two runner children over one host share its engine and nothing else of their stores (component tier)."""

from collections.abc import Iterator
from dataclasses import fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.runner.composition import build_host_process
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_config import BuiltRunner
from blizzard.runner.host_layout import HostLayout
from blizzard.runner.host_root import HostRoot
from blizzard.runner.hub.identity import IReadRunnerIdentityRepository, IRunnerIdentityStore, RunnerIdentity
from blizzard.runner.hub.outbound_buffer import IReadOutboundRepository
from blizzard.runner.store.runner_bound import RunnerBoundConnections
from blizzard.runner.stores import RunnerStores
from blizzard.runner.usage.repository import IWriteExternalUsageAttemptRepository
from tests.support.host_files import host_config_of
from tests.support.runner_fakes import REGISTERED_AT, migrated_store_at

_RUNNERS = ("rn_000a", "rn_000b")


@pytest.fixture
def _children(tmp_path: Path) -> Iterator[tuple[Engine, OwnedChild, OwnedChild]]:
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url, hub_url="http://127.0.0.1:9")
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    host_config = host_config_of(config)
    host = build_host_process(host_config)
    try:
        root = HostRoot[Any, Any].serving(host, host_config)
        try:
            first, second = (
                root.runners.open_composed(BuiltRunner(each, replace(config, runner_id=each)))[1] for each in _RUNNERS
            )
            yield host.engine, first, second
        finally:
            root.close()
    finally:
        host.close()


def test_two_children_share_the_engine_and_no_store(
    _children: tuple[Engine, OwnedChild, OwnedChild],
) -> None:
    engine, first, second = _children
    assert first.resolver.get(Engine) is second.resolver.get(Engine) is engine
    one, two = first.resolver.get(RunnerBoundConnections), second.resolver.get(RunnerBoundConnections)
    assert one is not two
    assert (one.bound_runner_id(), two.bound_runner_id()) == _RUNNERS
    mine, theirs = first.resolver.get(RunnerStores), second.resolver.get(RunnerStores)
    shared = [each.name for each in fields(RunnerStores) if getattr(mine, each.name) is getattr(theirs, each.name)]
    assert shared == []


def test_a_write_through_one_childs_port_is_invisible_to_the_other(
    _children: tuple[Engine, OwnedChild, OwnedChild],
) -> None:
    _, first, second = _children
    identity = RunnerIdentity(_RUNNERS[0], "name-a", REGISTERED_AT)

    first.resolver.get(IRunnerIdentityStore).record_runner_identity(identity)

    assert first.resolver.get(IReadRunnerIdentityRepository).runner_identity() == identity
    assert second.resolver.get(IReadRunnerIdentityRepository).runner_identity() is None


def test_a_usage_attempts_report_lands_in_the_recording_runners_outbox(
    _children: tuple[Engine, OwnedChild, OwnedChild],
) -> None:
    _, first, second = _children

    seq = first.resolver.get(IWriteExternalUsageAttemptRepository).record_external_usage_attempt(
        slug="subscription",
        sampled_at=datetime(2026, 1, 1, tzinfo=UTC),
        payload=None,
        report_kind="external_usage",
        report_payload="{}",
    )

    assert [fact.seq for fact in first.resolver.get(IReadOutboundRepository).pending_outbound()] == [seq]
    assert second.resolver.get(IReadOutboundRepository).pending_outbound() == []
