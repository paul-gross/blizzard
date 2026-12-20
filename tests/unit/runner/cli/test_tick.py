"""`runner tick` with no host serving its directory opens one standalone host root, through the opener its
collaborators carry, and closes it whether the pass completes or raises."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Unpack

import httpx2
import pytest

from tests.support.composed_host import runner_child, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.loop_roots import patch_tick
from tests.support.runner_fakes import runner_store_errors
from tests.support.runner_init_fakes import FakeInitHub, init_runner
from tests.support.runner_units import host_settings_unit
from tests.support.session_store_fakes import InMemorySessionStore
from tests.support.worker_http import bind_transport
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.clock import IClock, SystemClock
from winter_fleet.foundation.registry.interface import ScopeClosed
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.cli.runtime import InitCollaborators
from winter_fleet.runner.composition import (
    HostProcess,
)
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.host_root import HostRoot, StandaloneOptions, open_host_of_one
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerSet,
)
from winter_fleet.runner.lifecycle.registration import ISeedRunnerSettings
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.store.wiring import build_host_stores


class _RecordingOpener:
    """The production opener of the host of one, keeping each host it opened, and each host root served over one, to
    inspect after the command."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hosts: list[HostProcess] = []
        #: Each host root an opening served, kept whether or not its runner's child opened.
        self.roots: list[HostRoot[Any, Any]] = []
        #: Each runner child opened beneath a served root.
        self.children: list[OwnedChild] = []
        #: Whether the runner's child is opening, so a fault meant for it spares the tick's seeding.
        self.opening = False
        serving = HostRoot[Any, Any].serving
        open_composed = HostRunnerSet[Any, Any, Any].open_composed

        def recording(*args: Any, **kwargs: Any) -> HostRoot[Any, Any]:
            root = serving(*args, **kwargs)
            self.roots.append(root)
            return root

        def composing(
            runners: HostRunnerSet[Any, Any, Any], *args: Any, **kwargs: Any
        ) -> tuple[RunnerProcess, OwnedChild]:
            self.opening = True
            try:
                runner, child = open_composed(runners, *args, **kwargs)
            finally:
                self.opening = False
            self.children.append(child)
            return runner, child

        monkeypatch.setattr(HostRoot, "serving", recording)
        monkeypatch.setattr(HostRunnerSet, "open_composed", composing)

    def __call__(
        self, config: RunnerConfig, host_config: HostConfig, *, clock: IClock, **options: Unpack[StandaloneOptions]
    ) -> HostProcess:
        host = open_host_of_one(config, host_config, clock=clock, **options)
        self.hosts.append(host)
        return host


def _tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, fails: str | None) -> tuple[int, _RecordingOpener]:
    hub = FakeInitHub()
    root = tmp_path / "runner"
    assert init_runner(hub).invoke(blizzard, ["runner", "init", str(root)]).exit_code == 0

    def tick_once(process: RunnerProcess) -> None:
        assert runner_child(process).resolver.get(RunnerSettingsReader | None) is not None
        assert runner_child(process).resolver.get(ISeedRunnerSettings | None) is not None
        if fails == "pass":
            raise RuntimeError("the pass failed")

    patch_tick(monkeypatch, tick_once)
    opener = _RecordingOpener(monkeypatch)
    if fails == "reader":
        real = RunnerSettingsReader.__init__

        def reader(self: RunnerSettingsReader, *args: Any, **kwargs: Any) -> None:
            if opener.opening:
                raise RuntimeError("the settings reader failed")
            real(self, *args, **kwargs)

        monkeypatch.setattr(RunnerSettingsReader, "__init__", reader)
    collaborators = InitCollaborators(hub.clients, hub.host_clients, InMemorySessionStore(), open_host_of_one=opener)
    result = init_runner(hub).invoke(blizzard, ["runner", "tick", "--dir", str(root)], obj=collaborators)
    return result.exit_code, opener


@pytest.mark.parametrize("fails", [None, "pass", "reader"])
def test_tick_closes_the_host_root_it_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: str | None
) -> None:
    """On success, when the pass raises, and when the runner's settings reader fails to build as its child opens."""
    code, opener = _tick(tmp_path, monkeypatch, fails=fails)

    assert code == (0 if fails is None else 1)
    (host,) = opener.hosts
    with pytest.raises(ScopeClosed):
        host.infrastructure.resolver.get(HostRunnerSet)
    (root,) = opener.roots
    with pytest.raises(ScopeClosed):
        root.owner.resolver.get(HostRunnerSet)
    if fails == "reader":
        assert opener.children == []
        return
    (child,) = opener.children
    with pytest.raises(ScopeClosed):
        child.resolver.get(RunnerProcess)


def test_tick_layers_the_stored_host_record_over_its_runners_settings_through_the_registered_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = FakeInitHub()
    root = tmp_path / "runner"
    assert init_runner(hub).invoke(blizzard, ["runner", "init", str(root)]).exit_code == 0
    config = load_host_config(root)
    engine = create_engine_from_url(config.db_url)
    try:
        store = build_host_stores(engine, errors=runner_store_errors(), clock=SystemClock()).settings
        with host_settings_unit(store) as unit:
            store.write(
                Change("edit", sets={"worker_stdout.retention_days": 9}),
                if_match=store.revision(),
                validate=lambda entries: {},
                door="api",
                actor="test",
                transaction=unit,
            )
    finally:
        engine.dispose()
    seen: list[tuple[int | None, bool]] = []

    def tick_once(process: RunnerProcess) -> None:
        reader = runner_child(process).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        held = runner_get(process, HostSettingsReader)
        seen.append((reader.snapshot()[1].worker_stdout_retention_days, reader.host_settings is held))

    patch_tick(monkeypatch, tick_once)
    collaborators = InitCollaborators(hub.clients, hub.host_clients, InMemorySessionStore())

    result = init_runner(hub).invoke(blizzard, ["runner", "tick", "--dir", str(root)], obj=collaborators)

    assert result.exit_code == 0, result.output
    assert seen == [(9, True)]


@pytest.mark.parametrize(("args", "path"), [([], "/runners/rn_1/api/ticks"), (["--host"], "/api/host/ticks")])
def test_a_running_hosts_malformed_pass_answer_exits_1_naming_it_unreadable(
    tmp_path: Path, args: list[str], path: str
) -> None:
    HostLayout(tmp_path).socket_path.parent.mkdir(parents=True, exist_ok=True)
    HostLayout(tmp_path).socket_path.touch()

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/health":
            return httpx2.Response(200, json={})
        if request.url.path == "/api/host/runners":
            return httpx2.Response(
                200, json={"items": [{"runner_id": "rn_1", "name": "r", "state": "serving", "served": True}]}
            )
        assert request.url.path == path
        return httpx2.Response(200, json={"outcome": "completed", "secret": "do-not-print"})

    bound = bind_transport(answer)
    result = bound.runner.invoke(blizzard, ["runner", "tick", "--dir", str(tmp_path), *args])

    assert result.exit_code == 1, result.output
    assert f"POST {path.removeprefix('/api')}: unreadable answer from the runner at" in result.output
    assert "Traceback" not in result.output
    assert "do-not-print" not in result.output
