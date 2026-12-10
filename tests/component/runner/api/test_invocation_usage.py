"""The runner's bounded, chunk-filtered invocation provenance read, its services resolved from its runner's child:
over a served host root and over an app built without one, each refusal keeping its status and payload."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from blizzard.foundation.clock import SystemClock
from blizzard.foundation.registry.interface import ServiceAbsent
from blizzard.foundation.usage_kind import UsageKind
from blizzard.runner.api.wiring import HostRunnerRegistry
from blizzard.runner.app import build_hosted_app
from blizzard.runner.config import RunnerConfig
from blizzard.runner.harness.usage import UsageSample
from blizzard.runner.host_keys import ENV_HOST_SECRET_KEY
from blizzard.runner.host_layout import HostLayout
from blizzard.runner.hosting.model import HaltedRunner
from blizzard.runner.store.runner_bound import RunnerBoundConnections
from blizzard.runner.stores import IRunnerBinding
from blizzard.runner.usage.repository import InvocationCost, IReadUsageRepository
from tests.support.composed_host import open_host
from tests.support.config_inputs import create_runner_app, load_host_config
from tests.support.host_free_runner import store_less_host_free
from tests.support.host_seed import seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    SqlAlchemyRunnerStore,
    make_store,
    migrated_store_at,
    runner_store_errors,
)

_RUNNER = "rn_one"
_USAGE = "/api/chunks/ch_1/usage"


@dataclass
class _Binding:
    runner_id: str | None


def _record(store: SqlAlchemyRunnerStore, chunk: str, lease: str) -> None:
    store.record_usage(
        lease_id=lease,
        chunk_id=chunk,
        node_id="nd_build",
        epoch=1,
        generation=1,
        sample=UsageSample(
            kind="spawn",
            model="model",
            harness_id="claude_code",
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=None,
        ),
        cost=InvocationCost(cost_usd=None, estimated_cost_usd=None),
        recorded_at=datetime(2026, 10, 1, tzinfo=UTC),
    )


def test_invocation_usage_is_chunk_filtered_paged_and_attributed(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    store = make_store(db_url)
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url=db_url),
        store=store,
    )
    samples: list[tuple[str, str, UsageKind, str | None]] = [
        ("ch_1", "lease_1", "spawn", "claude_code"),
        ("ch_other", "lease_2", "spawn", "opencode"),
        ("ch_1", "lease_1", "judge", "claude_code"),
        ("ch_1", "lease_legacy", "spawn", None),
    ]
    for chunk, lease, kind, harness in samples:
        store.record_usage(
            lease_id=lease,
            chunk_id=chunk,
            node_id="nd_build",
            epoch=1,
            generation=1 if kind == "spawn" else 2,
            sample=UsageSample(
                kind=kind,
                model="model",
                harness_id=harness,
                input_tokens=1,
                output_tokens=1,
                cache_read_tokens=0,
                cache_create_tokens=0,
                cost_usd=None,
            ),
            cost=InvocationCost(cost_usd=None, estimated_cost_usd=None),
            recorded_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
    other_runner = make_store(db_url, runner_id="rn_other")
    other_runner.record_usage(
        lease_id="lease_other_runner",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        generation=1,
        sample=UsageSample(
            kind="spawn",
            model="other-model",
            harness_id="opencode",
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=None,
        ),
        cost=InvocationCost(cost_usd=None, estimated_cost_usd=None),
        recorded_at=datetime(2026, 10, 1, tzinfo=UTC),
    )

    client = runner_client(app)
    first = client.get("/api/chunks/ch_1/usage", params={"limit": 1})
    assert first.status_code == 200
    assert [(item["lease_id"], item["kind"], item["harness_id"]) for item in first.json()["items"]] == [
        ("lease_1", "spawn", "claude_code")
    ]
    second = client.get("/api/chunks/ch_1/usage", params={"limit": 1, "offset": 1})
    assert [(item["lease_id"], item["kind"], item["harness_id"]) for item in second.json()["items"]] == [
        ("lease_1", "judge", "claude_code")
    ]
    items = client.get("/api/chunks/ch_1/usage").json()["items"]
    assert items[:2] == first.json()["items"] + second.json()["items"]
    assert items[2]["harness_id"] is None
    assert client.get("/api/chunks/ch_unknown/usage").json()["items"] == []
    assert client.get("/api/chunks/ch_1/usage", params={"limit": 201}).status_code == 422


@pytest.fixture
def _hosted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient]:
    """A served host root over one runner ``rn_one`` that has recorded one invocation of ``ch_1``."""
    monkeypatch.delenv(ENV_HOST_SECRET_KEY, raising=False)
    db_url = f"sqlite:///{tmp_path / 'host.db'}"
    migrated_store_at(db_url)
    seal_runner_token(tmp_path, db_url, _RUNNER, "tok-one")
    HostLayout(tmp_path).config_path.write_text(
        f'db_url = "{db_url}"\nhub_url = "http://127.0.0.1:9"\nhost_token = "tok-host"\n\n'
        '[[workspace]]\nid = "workspace-local"\n\n'
        f'[[runner]]\nid = "{_RUNNER}"\nname = "r-one"\nprojects = []\n'
    )
    config = load_host_config(tmp_path)
    _record(make_store(db_url, runner_id=_RUNNER), "ch_1", "lease_1")
    _record(make_store(db_url, runner_id="rn_other"), "ch_1", "lease_other_runner")
    ready, halted = seed_runners(config, clock=SystemClock())
    opened = open_host(config, ready, halted=halted, store_hosts=True)
    hosted = build_hosted_app(ready[0].config, host=opened)
    try:
        with TestClient(hosted.app) as client:
            yield client
    finally:
        hosted.close()
        opened.close()


def test_a_served_host_root_pages_its_runners_own_invocations(_hosted: TestClient) -> None:
    response = _hosted.get(f"/runners/{_RUNNER}{_USAGE}")

    assert response.status_code == 200
    assert [item["lease_id"] for item in response.json()["items"]] == ["lease_1"]


def test_an_unknown_runner_answers_404(_hosted: TestClient) -> None:
    response = _hosted.get(f"/runners/nope{_USAGE}")

    assert (response.status_code, response.json()) == (404, {"detail": "no runner nope on this host"})


def test_a_halted_runner_answers_503_naming_its_halt(_hosted: TestClient) -> None:
    halted = HaltedRunner("broken", "rn_broken", ("failed to start at worker_shell: no shell",))
    cast(FastAPI, _hosted.app).state.host_resolver.get(HostRunnerRegistry).halt(halted)

    response = _hosted.get(f"/runners/rn_broken{_USAGE}")

    assert (response.status_code, response.json()) == (503, {"detail": halted.describe()})


def test_an_app_without_a_runner_store_answers_503_naming_it(tmp_path: Path) -> None:
    with runner_client(create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))) as client:
        response = client.get(_USAGE)

    assert (response.status_code, response.json()) == (
        503,
        {"detail": "runner store not wired — start via `blizzard runner host`"},
    )


def test_a_store_bound_to_no_runner_answers_503_naming_the_cause(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    store = make_store(db_url)
    unbound = RunnerBoundConnections(store.engine, runner_store_errors())
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url=db_url), store=store, services={RunnerBoundConnections: unbound}
    )
    with runner_client(app) as client:
        response = client.get(_USAGE)

    assert (response.status_code, response.json()) == (
        503,
        {"detail": "runner store is bound to no runner id — the host binds it from its configured id at startup"},
    )


def test_an_unbound_binding_without_a_store_answers_503_naming_the_binding(tmp_path: Path) -> None:
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url="sqlite://"), services={IRunnerBinding | None: _Binding(None)}
    )
    with runner_client(app) as client:
        response = client.get(_USAGE)

    assert (response.status_code, response.json()) == (
        503,
        {"detail": "runner store is bound to no runner id — the host binds it from its configured id at startup"},
    )


def test_the_export_app_builds_and_a_store_less_runner_refuses_its_usage_as_the_runner_store() -> None:
    with store_less_host_free() as (_, child):
        assert child.resolver.get(cast("type[IRunnerBinding | None]", IRunnerBinding | None)) is None
        with pytest.raises(ServiceAbsent) as refused:
            child.resolver.get(IReadUsageRepository)

    assert refused.value.label == "runner store"
