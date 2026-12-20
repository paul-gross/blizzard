"""`runner tick` with no host serving its directory, and `runner add` refused on a stopped host: each runs on one
container it opens over the host's store and closes, on failure too. The tick's host of one serves what a host
serving the selected runner alone would — the store's records, the runner's own subscriptions and tool profile —
stamped by the carrier's wall clock."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.support.composed_host import runner_get
from tests.support.config_inputs import load_host_config
from tests.support.hub_tokens import drop_sealed_tokens, opened_hub_token
from tests.support.loop_roots import patch_tick
from tests.support.runner_add_retire import (
    _registered,  # pyright: ignore[reportPrivateUsage]
    _run,  # pyright: ignore[reportPrivateUsage]
)
from tests.support.runner_fakes import runner_store_errors
from tests.support.runner_init_fakes import FakeHostHubClient, FakeInitHub
from tests.support.runner_settings_store import runner_settings_store
from tests.support.runner_units import runner_settings_unit
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.clock import FixedClock, SystemClock
from winter_fleet.foundation.registry.interface import ScopeClosed
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import host_root
from winter_fleet.runner.cli import host_command_root
from winter_fleet.runner.config import SubscriptionDeclaration
from winter_fleet.runner.environments.workspaces import HostWorkspaces
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.roster import IReadHostRoster
from winter_fleet.runner.hub.client import HostRefusalReason, HostRefused
from winter_fleet.runner.hub.sealed_tokens import StoredTokenState
from winter_fleet.runner.loop.host_tick import HostTickInForce
from winter_fleet.runner.process.child_env import ToolProfileHolder
from winter_fleet.runner.store.schema import hosted_runner_facts, hosted_runners
from winter_fleet.runner.store.wiring import build_host_stores
from winter_fleet.runner.subscriptions.subscription_sampler import PROVIDER_ANTHROPIC

pytestmark = pytest.mark.usefixtures("short_host_sockets")

#: The carrier's wall clock, far from the system's.
_CARRIER_NOW = datetime(2031, 3, 4, 5, 6, 7, tzinfo=UTC)


@dataclass
class _Containers:
    """Every container a root opened during the command, kept to inspect after it."""

    opened: list[Any] = field(default_factory=list[Any])

    def recording(self, build: Callable[..., Any]) -> Callable[..., Any]:
        def recorded(*args: Any, **kwargs: Any) -> Any:
            container = build(*args, **kwargs)
            self.opened.append(container)
            return container

        return recorded


def _containers(monkeypatch: pytest.MonkeyPatch) -> _Containers:
    containers = _Containers()
    for module in (host_root, host_command_root):
        monkeypatch.setattr(module, "build_container", containers.recording(module.build_container))
    return containers


def _carrier_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    carrier = CliCollaborators.production()
    stamped = CliCollaborators(carrier.client_factory, carrier.clock, FixedClock(_CARRIER_NOW), carrier.monotonic_clock)

    def production(cls: type[CliCollaborators]) -> CliCollaborators:
        return stamped

    monkeypatch.setattr(CliCollaborators, "production", classmethod(production))


def _runner_settings(root: Path, runner_id: str, sets: dict[str, object]) -> None:
    with runner_settings_store(root, runner_id) as settings, runner_settings_unit(settings) as tx:
        settings.write(
            Change("edit", sets=sets),
            if_match=settings.snapshot().revision,
            validate=lambda entries: {},
            door="api",
            actor="test",
            transaction=tx,
        )


def _unhosted(root: Path) -> None:
    engine = create_engine_from_url(load_host_config(root).db_url)
    try:
        with engine.begin() as conn:
            conn.execute(hosted_runner_facts.delete())
            conn.execute(hosted_runners.delete())
    finally:
        engine.dispose()


def _hosted_at(root: Path, runner_id: str) -> list[datetime]:
    engine = create_engine_from_url(load_host_config(root).db_url)
    try:
        hosted = build_host_stores(engine, errors=runner_store_errors(), clock=SystemClock()).hosted_runners
        return [fact.recorded_at for fact in hosted.facts(runner_id)]
    finally:
        engine.dispose()


@dataclass
class _Served:
    """What the tick's host served as its pass ran."""

    workspaces: tuple[str, ...] = ()
    retired: tuple[str, ...] = ()
    subscriptions: tuple[str, ...] = ()
    tool_env: dict[str, str] = field(default_factory=dict[str, str])


def _serving(monkeypatch: pytest.MonkeyPatch) -> list[_Served]:
    seen: list[_Served] = []

    def tick_once(process: RunnerProcess) -> None:
        registry = runner_get(process, HostWorkspaces).current()
        seen.append(
            _Served(
                workspaces=registry.ids(),
                retired=tuple(entry.workspace_id for entry in registry.retired_entries()),
                subscriptions=tuple(
                    s.slug for s in runner_get(process, HostTickInForce[SubscriptionDeclaration]).subscriptions()
                ),
                tool_env=dict(runner_get(process, ToolProfileHolder).current().pairs),
            )
        )

    patch_tick(monkeypatch, tick_once)
    return seen


def test_a_stopped_tick_serves_the_runner_as_a_host_of_it_alone_would_on_one_container(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two subscriptions, a workspace and a subscription only the store's records hold, a retired workspace, and a
    host ``[tools]`` profile apart from the runner's ``[worker]`` one: the pass is served the active workspaces, the
    runner's subscription alone and the runner's tool profile, and the seed stamps by the carrier's clock."""
    root = _registered(tmp_path, fake_init_hub)
    where = ("--dir", str(root))
    for slug in ("sub-a", "sub-b"):
        made = _run(
            fake_init_hub, "subscription", "create", slug, f'name="{slug}"', f'provider="{PROVIDER_ANTHROPIC}"', *where
        )
        assert made.exit_code == 0, made.output
    for workspace in ("ws-store", "ws-old"):
        made = _run(fake_init_hub, "workspace", "create", workspace, f'root="{tmp_path / workspace}"', *where)
        assert made.exit_code == 0, made.output
    assert _run(fake_init_hub, "workspace", "retire", "ws-old", *where).exit_code == 0
    _runner_settings(root, "rn_init1", {"subscription": "sub-b", "worker.env_passthrough": ["RUNNER_ONLY"]})
    config_path = HostLayout(root).config_path
    config_path.write_text(config_path.read_text() + '\n[tools]\nenv_passthrough = ["HOST_ONLY"]\n')
    monkeypatch.setenv("HOST_ONLY", "host")
    monkeypatch.setenv("RUNNER_ONLY", "runner")
    _unhosted(root)
    _carrier_clock(monkeypatch)
    containers = _containers(monkeypatch)
    seen = _serving(monkeypatch)

    result = _run(fake_init_hub, "tick", *where)

    assert result.exit_code == 0, result.output
    (served,) = seen
    assert set(served.workspaces) == {"workspace-local", "ws-store"}
    assert served.retired == ()
    assert served.subscriptions == ("sub-b",)
    assert served.tool_env.get("RUNNER_ONLY") == "runner" and "HOST_ONLY" not in served.tool_env
    assert _hosted_at(root, "rn_init1") == [_CARRIER_NOW]
    assert len(containers.opened) == 1
    with pytest.raises(ScopeClosed):
        containers.opened[0].resolver.get(IReadHostRoster)
    assert os.environ["HOST_ONLY"] == "host"


def test_a_stopped_tick_refuses_a_workspace_record_that_will_not_build_with_its_reason(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _registered(tmp_path, fake_init_hub)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("standing prompt")
    made = _run(
        fake_init_hub,
        "workspace",
        "create",
        "ws-prompted",
        f'root="{tmp_path / "prompted"}"',
        f'prompt_file="{prompt}"',
        "--dir",
        str(root),
    )
    assert made.exit_code == 0, made.output
    prompt.unlink()
    containers = _containers(monkeypatch)
    seen = _serving(monkeypatch)

    result = _run(fake_init_hub, "tick", "--dir", str(root))

    assert result.exit_code == 1
    assert f"Error: workspace ws-prompted: prompt_file does not exist: {prompt}" in result.output
    assert seen == []
    (container,) = containers.opened
    with pytest.raises(ScopeClosed):
        container.resolver.get(IReadHostRoster)


def test_a_stopped_tick_of_a_runner_holding_no_sealed_token_halts_naming_token_set_and_imports_nothing(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The variable and the ``.env`` line a host once imported from are no source: the runner halts, and the tick
    seals nothing."""
    root = _registered(tmp_path, fake_init_hub)
    drop_sealed_tokens(load_host_config(root).db_url)
    with (root / ".env").open("a") as env:
        env.write("BZ_HUB_TOKEN_RUNNER_LOCAL=init-token-1\n")
    monkeypatch.setenv("BZ_HUB_TOKEN_RUNNER_LOCAL", "init-token-1")
    seen = _serving(monkeypatch)

    result = _run(fake_init_hub, "tick", "--dir", str(root))

    assert result.exit_code == 1
    assert "has no hub token: set it with `winter-fleet runner token set --runner runner-local`" in result.output
    assert seen == []
    stored = opened_hub_token(root, load_host_config(root).db_url, "rn_init1", environ=os.environ)
    assert stored.state is StoredTokenState.ABSENT


def test_a_stopped_add_the_hub_refuses_closes_its_root(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _registered(tmp_path, fake_init_hub)

    def refused(self: FakeHostHubClient, name: str, *, projects: tuple[str, ...] | None = None) -> HostRefused:
        return HostRefused(HostRefusalReason.CREDENTIAL_REFUSED, 401, "unknown host token")

    monkeypatch.setattr(FakeHostHubClient, "add_runner", refused)
    containers = _containers(monkeypatch)

    result = _run(fake_init_hub, "add", "r2", "--project", "default", "--dir", str(root))

    assert result.exit_code == 1
    assert "refuses this host's token, so it did not add runner r2" in result.output
    (container,) = containers.opened
    with pytest.raises(ScopeClosed):
        container.resolver.get(IReadHostRoster)
