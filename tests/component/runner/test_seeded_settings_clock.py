"""The settings a host graph seeds for a named runner are stamped by the clock the graph was opened on (component
tier)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.config_inputs import FLAG_REGISTRY, STRICT
from tests.support.host_files import write_minimal_host
from tests.support.hub_tokens import seal_runner_token
from tests.support.runner_fakes import make_store
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_root import open_host_of_one
from winter_fleet.runner.host_seeding import HostedRunnerSeeder
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore

_AT = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)


def test_seeded_settings_carry_the_graphs_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\nhub_url = "http://127.0.0.1:9"')
    config = HostConfig.load(tmp_path, flag_registry=FLAG_REGISTRY, strict=STRICT, defer_tool_agreement=True)
    (entry,) = config.runners
    assert entry.id is not None
    store = make_store(url, entry.id)
    seal_runner_token(tmp_path, url, entry.id, "test-token")
    RunnerIdentityStore(store.connections).record_runner_identity(RunnerIdentity(entry.id, entry.name, _AT))

    host = open_host_of_one(config.host_view(), config, clock=FixedClock(_AT))
    try:
        host.infrastructure.resolver.get(HostedRunnerSeeder).seed([entry], lambda _line: None)
    finally:
        host.close()

    changes = RunnerSettingsStore(store.connections, FixedClock(_AT)).changes(limit=10)
    assert changes and {change.recorded_at for change in changes} == {_AT}
