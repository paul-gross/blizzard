"""The identity client a runner's composition root builds, owns and closes; the watch it feeds."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import Engine

import winter_fleet.runner.composition as composition
from tests.support.composed_host import (
    build_host_process,
    host_get,
    host_runners,
    runner_child,
    runner_get,
    serving_root,
    start_on,
)
from tests.support.host_files import host_config_of
from tests.support.hub_tokens import host_hub_tokens
from tests.support.runner_fakes import migrated_store_at
from tests.support.standalone import held_host_config
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.secrets.value import SecretValue
from winter_fleet.runner.composition import (
    HostProcess,
)
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hosting.ports import (
    RunnerStartFailed,
)
from winter_fleet.runner.hosting.retirement import HubNoticedRetirement, RetirementNotices
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.hub.identity_service import RetiredRunnerWatch
from winter_fleet.runner.hub.internal import runner_infrastructure
from winter_fleet.runner.hub.internal.http_hub import RunnerIdentityTransport
from winter_fleet.runner.stores import HostStores, RunnerStores

_RUNNER_ID = "rn_a"


def _config(tmp_path: Path) -> RunnerConfig:
    config = RunnerConfig(
        root=tmp_path, db_url=HostLayout(tmp_path).default_db_url, hub_url="http://hub.test", hub_token="old"
    )
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    return config


def _host(config: RunnerConfig) -> HostProcess:
    built = BuiltRunner(_RUNNER_ID, dataclasses.replace(config, runner_id=_RUNNER_ID))
    return build_host_process(host_config_of(config), [built])


def _second(config: RunnerConfig, **changes: object) -> BuiltRunner:
    return BuiltRunner("rn_b", dataclasses.replace(config, runner_id="rn_b", **changes))


def _client(child: OwnedChild | None) -> httpx2.Client:
    assert child is not None
    return child.resolver.get(RunnerIdentityTransport).client


def _retired_answer(request: httpx2.Request, seen: list[str]) -> httpx2.Response:
    seen.append(request.headers.get("authorization", ""))
    return httpx2.Response(
        401,
        json={
            "type": "urn:blizzard:problem:runner-identity",
            "title": "Denied",
            "detail": "retired",
            "instance": "/",
            "reason": "retired",
            "runner_id": "rn_b",
        },
    )


def test_the_watch_reads_the_runners_own_identity_store_and_records_into_the_hosts_hosted_runners(
    tmp_path: Path,
) -> None:
    host = _host(_config(tmp_path))
    try:
        [runner] = host_runners(host)
        watch = runner_get(runner, RetiredRunnerWatch)
        assert watch._rows is runner_get(runner, RunnerStores).identity  # pyright: ignore[reportPrivateUsage]
        retirement = watch._retirement  # pyright: ignore[reportPrivateUsage]
        assert isinstance(retirement, HubNoticedRetirement)
        assert retirement.hosted is host_get(host, HostStores).hosted_runners
        assert retirement.notices is host_get(host, RetirementNotices)
    finally:
        host.close()


def test_one_instrumented_client_serves_every_identity_call_and_presents_the_replaced_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    with host_hub_tokens(config.root, config.db_url) as tokens:
        tokens.seal_if_absent("rn_b", SecretValue("old"))
    seen: list[str] = []
    built: list[httpx2.Client] = []
    instrumented: list[httpx2.Client] = []
    real_client = httpx2.Client

    def recording_client(*args: object, **kwargs: object) -> httpx2.Client:
        kwargs["transport"] = httpx2.MockTransport(lambda request: _retired_answer(request, seen))
        client = real_client(*args, **kwargs)
        built.append(client)
        return client

    monkeypatch.setattr(composition.httpx2, "Client", recording_client)
    host = _host(config)
    root = serving_root(held_host_config(host), host)
    try:
        monkeypatch.setattr(host_get(host, IPlatformTracing), "instrument_client", instrumented.append)
        built.clear()
        runner = start_on(root, _second(config, hub_token=""))
        assert host_runners(host)[-1] is runner
        client = _client(runner_child(runner))
        assert built == [client] == instrumented
        record = RunnerIdentity(runner_id="rn_b", runner_name="b", registered_at=datetime(2026, 1, 1, tzinfo=UTC))
        runner_get(runner, RunnerStores).identity.record_runner_identity(record)
        assert runner_get(runner, RetiredRunnerWatch).record_if_retired() is True
        with host_hub_tokens(config.root, config.db_url) as tokens:
            tokens.replace("rn_b", "new", verdict=None)
        runner_get(runner, HubTokenHolder).refresh()
        assert runner_get(runner, RetiredRunnerWatch).record_if_retired() is False
        assert seen == ["Bearer old", "Bearer new"]
        assert built == [client]
    finally:
        root.close()
        host.close()


def test_a_hosts_close_and_a_runners_close_each_close_its_identity_client(tmp_path: Path) -> None:
    config = _config(tmp_path)
    host = _host(config)
    root = serving_root(held_host_config(host), host)
    [original] = host_runners(host)
    added = start_on(root, _second(config))
    clients = [_client(runner_child(original)), _client(runner_child(added))]
    assert all(not client.is_closed for client in clients)
    root.close()
    assert [client.is_closed for client in clients] == [False, True]
    host.close()
    assert all(client.is_closed for client in clients)


def test_closing_a_host_with_a_borrowed_root_still_closes_its_original_runner(tmp_path: Path) -> None:
    config = _config(tmp_path)
    host = _host(config)
    [runner] = host_runners(host)
    client = _client(runner_child(runner))
    root = serving_root(held_host_config(host), host)
    try:
        host.close()
        assert client.is_closed
    finally:
        root.close()


def test_a_build_that_fails_after_the_client_opens_closes_it_and_leaves_the_hosts_resources_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    host = _host(config)
    opened: list[httpx2.Client] = []
    real_client = httpx2.Client

    def recording_client(*args: object, **kwargs: object) -> httpx2.Client:
        client = real_client(*args, **kwargs)
        opened.append(client)
        return client

    def failing(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("build failed after the client opened")

    shutdowns: list[bool] = []
    cleared: list[HarnessSets] = []
    shutdown, clear = composition.SpawnerExecutor.shutdown, HarnessSets.clear

    def recording_shutdown(executor: composition.SpawnerExecutor, wait: bool = True, **kwargs: Any) -> None:
        shutdowns.append(wait)
        shutdown(executor, wait, **kwargs)

    def recording_clear(sets: HarnessSets) -> None:
        cleared.append(sets)
        clear(sets)

    monkeypatch.setattr(composition.httpx2, "Client", recording_client)
    monkeypatch.setattr(runner_infrastructure, "RetiredRunnerWatch", failing)
    monkeypatch.setattr(composition.SpawnerExecutor, "shutdown", recording_shutdown)
    monkeypatch.setattr(HarnessSets, "clear", recording_clear)
    [original] = host_runners(host)
    held = _client(runner_child(original))
    root = serving_root(held_host_config(host), host)
    try:
        with pytest.raises(RunnerStartFailed, match="build failed") as failed:
            start_on(root, _second(config))
        assert failed.value.step == "compose"
        assert opened and all(client.is_closed for client in opened)
        assert shutdowns == [True] and len(cleared) == 1
        assert not held.is_closed
        with host.infrastructure.resolver.get(Engine).connect():
            pass
    finally:
        root.close()
        host.close()
