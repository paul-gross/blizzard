"""A hosted wrapper releases only the host it constructs itself."""

import functools
import sqlite3
from pathlib import Path
from types import ModuleType
from typing import NoReturn

import pytest
from sqlalchemy import Engine

from tests.support.runner_fakes import FIXTURE_RUNNER_ID, migrated_store_at
from tests.support.standalone import held_host_config, hosted_app, open_standalone_of, standalone_runner
from winter_fleet.runner.api.app_roles import AppHubClient, ArchivedTranscriptClient, HubProxyClient
from winter_fleet.runner.app import build_hosted_app, build_hosted_app_over_process
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.leases import wiring as leases_wiring
from winter_fleet.runner.subscriptions.internal.usage_http_client import LazyUsageHttpClient
from winter_fleet.runner.throttle import wiring as throttle_wiring


@pytest.mark.parametrize("ownership", ["owned", "host"])
def test_hosted_close_respects_engine_ownership(tmp_path: Path, ownership: str) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    graph = None if ownership == "owned" else standalone_runner(config, runner_id=FIXTURE_RUNNER_ID)
    if graph is None:
        hosted = hosted_app(config)
    else:
        hosted = build_hosted_app_over_process(config, graph.host, host_config=held_host_config(graph.host))
    usage_client = graph.host_get(LazyUsageHttpClient)() if graph is not None else None
    resolver = hosted.root.owner.resolver
    hub_http_client = resolver.get(AppHubClient).client
    runner_clients = [
        client
        for live in hosted.runners.live()
        if live.child is not None
        for client in (
            live.child.resolver.get(ArchivedTranscriptClient).client,
            live.child.resolver.get(HubProxyClient).client,
        )
    ]

    try:
        try:
            with resolver.get(Engine).connect() as connection:
                raw = connection.connection.driver_connection
                assert isinstance(raw, sqlite3.Connection)
                raw.execute("SELECT 1")
        finally:
            hosted.close()
        # The app's hub client is the host scope's: closed with an owned host, left open over a caller's.
        assert hub_http_client.is_closed is (graph is None)
        assert all(client.is_closed for client in runner_clients)
        if graph is None:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                raw.execute("SELECT 1")
        else:
            assert usage_client is not None and not usage_client.is_closed
            assert raw.execute("SELECT 1").fetchone() == (1,)
            with graph.host.infrastructure.resolver.get(Engine).connect() as connection:
                assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
    finally:
        if graph is not None:
            graph.close()
    if graph is not None:
        assert hub_http_client.is_closed
        assert usage_client is not None and usage_client.is_closed
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            raw.execute("SELECT 1")


@pytest.mark.parametrize(
    ("wiring", "factory"), [(leases_wiring, "ask_service"), (throttle_wiring, "pause_service")], ids=["asks", "pause"]
)
def test_a_route_service_that_fails_to_build_fails_the_runners_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wiring: ModuleType, factory: str
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)

    @functools.wraps(getattr(wiring, factory))
    def unbuildable(*args: object, **kwargs: object) -> NoReturn:
        raise ValueError("bad entry")

    monkeypatch.setattr(wiring, factory, unbuildable)
    opened = open_standalone_of(config)  # The child opens: nothing before wiring builds a route service.

    with pytest.raises(ValueError, match="bad entry"):
        build_hosted_app(config, opened)
