"""The floor-clear routes (component tier): a subscription's floor cleared on the host by slug, a runner's own cleared
under its prefix — ``404`` for a slug the host does not declare, ``409`` naming the slug for a runner that spends
one — each clear recorded with who made it and read back as the newest."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from blizzard.foundation.clock import FixedClock, IClock
from blizzard.runner import composition
from blizzard.runner.app import HostedApp, build_hosted_app_over_process
from blizzard.runner.composition import HostProcess
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.stores import HostStores
from blizzard.runner.subscriptions.subscription_sampler import PROVIDER_ANTHROPIC
from blizzard.runner.throttle.floor_clear import SubscriptionFloorClearService
from blizzard.runner.throttle.usage_limits import FloorClear
from blizzard.wire.floor import RUNNER_SPENDS_SUBSCRIPTION
from blizzard.wire.runner_settings import SUBSCRIPTION_UNKNOWN
from tests.support.composed_host import host_get
from tests.support.config_inputs import create_runner_app
from tests.support.host_files import host_config_of
from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_host_stores, make_store
from tests.support.standalone import held_host_config

_NOW = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
_PLAN = SubscriptionDeclaration(slug="team-plan", name="Team plan", provider=PROVIDER_ANTHROPIC)


def _client(tmp_path: Path, *, spends: bool) -> tuple[TestClient, SqlAlchemyRunnerStore, RunnerConfig]:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    config = RunnerConfig(
        root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}", subscriptions=(_PLAN,) if spends else ()
    )
    clock = FixedClock(_NOW)
    app = create_runner_app(
        config,
        subscriptions=(_PLAN,),
        clock=clock,
        store=store,
    )
    return TestClient(app), store, config


@contextmanager
def _served_host(tmp_path: Path) -> Generator[tuple[TestClient, HostedApp, HostProcess]]:
    """A served host declaring :data:`_PLAN`, its wall clock fixed at :data:`_NOW`."""
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}", subscriptions=(_PLAN,))
    make_store(config.db_url)
    clock = FixedClock(_NOW)
    with patch.object(composition, "resolve_clock", return_value=clock):
        host = composition.build_host_process(host_config_of(config))
    hosted = build_hosted_app_over_process(config, host, host_config=held_host_config(host))
    try:
        with TestClient(hosted.app) as client:
            yield client, hosted, host
    finally:
        hosted.close()
        host.close()


def test_a_subscription_clear_records_who_cleared_it(tmp_path: Path) -> None:
    with _served_host(tmp_path) as (client, _hosted, host):
        resp = client.post("/api/host/subscriptions/team-plan/floor/clear", json={"by": "alice"})

        assert resp.status_code == 200, resp.text
        assert resp.json() == {"slug": "team-plan", "cleared_at": "2026-10-22T12:00:00+00:00", "by": "alice"}
        assert host_get(host, HostStores).usage_limits.latest_floor_clear("team-plan") == FloorClear(_NOW, "alice")


def test_served_host_graph_uses_its_injected_clock(tmp_path: Path) -> None:
    with _served_host(tmp_path) as (_client, hosted, host):
        assert host_get(host, IClock).now() == _NOW
        assert hosted.root.owner.resolver.get(IClock) is host_get(host, IClock)


def test_a_subscription_clear_defaults_its_author_to_the_operator(tmp_path: Path) -> None:
    with _served_host(tmp_path) as (client, _hosted, _host):
        resp = client.post("/api/host/subscriptions/team-plan/floor/clear", json={})

        assert resp.status_code == 200, resp.text
        assert resp.json()["by"] == "operator"


def test_an_undeclared_subscription_is_not_found(tmp_path: Path) -> None:
    with _served_host(tmp_path) as (client, _hosted, host):
        resp = client.post("/api/host/subscriptions/nobody/floor/clear", json={})

        assert resp.status_code == 404, resp.text
        assert resp.headers["content-type"] == "application/problem+json"
        assert (resp.json()["type"], resp.json()["code"]) == (SUBSCRIPTION_UNKNOWN, "subscription_unknown")
        assert resp.json()["detail"] == "no subscription nobody on this host"
        assert host_get(host, HostStores).usage_limits.latest_floor_clear("nobody") is None


def test_the_subscription_clear_is_the_host_graphs_one_service_across_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[SubscriptionFloorClearService] = []
    clear = SubscriptionFloorClearService.clear

    def recording(service: SubscriptionFloorClearService, slug: str, *, by: str) -> FloorClear:
        served.append(service)
        return clear(service, slug, by=by)

    monkeypatch.setattr(SubscriptionFloorClearService, "clear", recording)
    with _served_host(tmp_path) as (client, hosted, _host):
        for by in ("alice", "bob"):
            assert client.post("/api/host/subscriptions/team-plan/floor/clear", json={"by": by}).status_code == 200

        assert served == [hosted.root.owner.resolver.get(SubscriptionFloorClearService)] * 2


def test_a_subscription_clear_on_an_app_with_no_host_stores_is_not_wired(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}", subscriptions=(_PLAN,))
    with TestClient(create_runner_app(config, subscriptions=(_PLAN,))) as client:
        resp = client.post("/api/host/subscriptions/team-plan/floor/clear", json={})

    assert resp.status_code == 503, resp.text
    assert resp.json() == {"detail": "subscription floor-clear service not wired — start via `blizzard runner host`"}


def test_a_runner_spending_none_clears_its_own_floor(tmp_path: Path) -> None:
    client, store, config = _client(tmp_path, spends=False)

    resp = client.post(f"/runners/{config.served_id()}/api/runner/floor/clear", json={"by": "bob"})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"slug": None, "cleared_at": "2026-10-22T12:00:00+00:00", "by": "bob"}
    assert store.latest_floor_clear() == FloorClear(_NOW, "bob")


def test_a_runner_spending_a_subscription_refuses_its_own_clear_naming_the_slug(tmp_path: Path) -> None:
    client, store, config = _client(tmp_path, spends=True)

    resp = client.post(f"/runners/{config.served_id()}/api/runner/floor/clear", json={})

    assert resp.status_code == 409, resp.text
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["type"] == RUNNER_SPENDS_SUBSCRIPTION
    assert resp.json()["detail"] == {
        "slug": "team-plan",
        "message": "the runner spends subscription 'team-plan'; clear that subscription's floor instead",
    }
    assert store.latest_floor_clear() is None
    assert make_host_stores(store).usage_limits.latest_floor_clear("team-plan") is None
