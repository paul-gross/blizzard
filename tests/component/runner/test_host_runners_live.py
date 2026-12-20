"""Runners added and retired on a running host (component tier): the host tick reconciles its live runners against the
store's hosted ones — it starts an added runner and drains a retired one — while the runners beside it keep ticking."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast

import pytest
import structlog
from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, HTTPException, Request
from fastapi.testclient import TestClient

import winter_fleet.foundation.store.engine as store_engine
import winter_fleet.runner.app as runner_app
import winter_fleet.runner.composition as composition
import winter_fleet.runner.host_seeding as host_seeding
import winter_fleet.runner.loop_wiring as loop_wiring
from tests.support.composed_host import host_get, host_runners
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_runners
from tests.support.hosting_units import admit_runner
from tests.support.hub_tokens import host_hub_tokens, seal_runner_token
from tests.support.loop_roots import runner_threads
from tests.support.runner_fakes import make_store, migrated_store_at
from tests.support.runner_probe import PROBE_PATH, mount_runner_probe
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing, SpanStamp
from winter_fleet.foundation.registry.interface import ScopeClosed
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.foundation.secrets.value import SecretValue
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.runner.api.wiring import HostRunnerRegistry
from winter_fleet.runner.app import HostedApp, build_hosted_app_over_process
from winter_fleet.runner.composition import (
    HostProcess,
    HostReadiness,
    RunnerCompose,
    SpawnerExecutor,
    _each_served,  # pyright: ignore[reportPrivateUsage]
)
from winter_fleet.runner.config import SubscriptionDeclaration
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_root import HostRoot
from winter_fleet.runner.host_seeding import (
    HostedRunnerSeeder,
    StoreHostedRunners,
)
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.model import (
    CLI,
    OPERATOR,
    HostedRunnerOp,
    HostingFact,
    RunnerAdmission,
    RunnerProcess,
)
from winter_fleet.runner.hosting.ports import (
    IHostedRunnerSource,
    IRunnerDrivers,
    RunnerStartFailed,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerReconcile,
    HostRunnerRoster,
    HostRunnerSet,
    LiveRunner,
    NoDrivers,
    RunnerStartFailures,
)
from winter_fleet.runner.hosting.retirement import HubNoticedRetirement
from winter_fleet.runner.hosting.service import HostedRunnerService
from winter_fleet.runner.hub.host_registration import IRunnerRetirements
from winter_fleet.runner.hub.identity import HostStanding, RunnerIdentity
from winter_fleet.runner.hub.identity_service import RetiredRunnerWatch
from winter_fleet.runner.hub.internal.http_hub import RunnerIdentityTransport
from winter_fleet.runner.hub.sealed_tokens import HubTokens
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.host_tick import HostTick, HostTickInForce
from winter_fleet.runner.loop.step_passes import HostPassStepper
from winter_fleet.runner.loop_wiring import RunnerStepper
from winter_fleet.runner.route_paths import runner_prefix
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.stores import HostStores
from winter_fleet.runner.tracing.platform import identity_stamp
from winter_fleet.runner.tracing.sweep import RejectedTracingAnnouncement
from winter_fleet.runner.transactions import IHostTransactions, hosting_lock

_ADDED = "rn_night1"
_NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)


@dataclass
class _Ticks:
    """Every runner tick, by the identity holder of the runner it ran for."""

    seen: list[object] = field(default_factory=list[object])

    def __call__(self, ctx: LoopContext) -> None:
        self.seen.append(ctx.identity)

    def of(self, runner: RunnerProcess) -> int:
        return sum(1 for identity in self.seen if identity is runner.identity)


@dataclass
class _Registration:
    """The host's registration step, standing in for a hub: ``on_report`` runs at each report."""

    on_report: Callable[[], None] = lambda: None
    runs: int = 0

    def run(self) -> None:
        self.runs += 1
        self.on_report()


@dataclass
class _Resume:
    """A runner's resume hooks, counting its shutdown marking."""

    shutdowns: int = 0

    def on_startup(self) -> int:
        return 0

    def recover_takeovers(self) -> int:
        return 0

    def reconcile_sessions(self) -> int:
        return 0

    def on_shutdown(self) -> int:
        self.shutdowns += 1
        return 0


@dataclass
class _World:
    root: Path
    url: str
    config: HostConfig
    host: HostProcess
    hosted: HostedApp
    ticks: _Ticks
    registration: _Registration

    def runner(self, runner_id: str) -> RunnerProcess:
        return next(runner for runner in host_runners(self.host) if runner.runner_id == runner_id)

    def built(self, runner_id: str) -> BuiltRunner:
        child = self.hosted.runners.child_of(runner_id)
        assert child is not None
        return child.resolver.get(BuiltRunner)

    def live(self, runner_id: str) -> LiveRunner[Any, Any]:
        live = self.hosted.runners.get(runner_id)
        assert live is not None
        return live

    def stepper(self, runner_id: str) -> RunnerStepper:
        return cast(Any, self.live(runner_id).wired).stepper

    def host_pass(self) -> None:
        assert self.hosted.root.owner.resolver.get(HostPassStepper).request().outcome is SweepPassOutcome.COMPLETED

    def tick(self, runner_id: str) -> None:
        assert self.stepper(runner_id).request().outcome is SweepPassOutcome.COMPLETED

    def add(self, runner_id: str = _ADDED, name: str = "night-1", *, agents: object = 1, sealed: bool = True) -> None:
        """What an add writes: the runner's token, identity, first settings and hosting, as one admission."""
        if sealed:
            with host_hub_tokens(self.root, self.url) as tokens:
                tokens.seal_if_absent(runner_id, SecretValue(f"token-{runner_id}"))
        store = make_store(self.url, runner_id)
        admit_runner(
            store.engine,
            RunnerAdmission(
                identity=RunnerIdentity(runner_id, name, _NOW),
                entries={"name": Entry(name), "projects": Entry([]), "agents": Entry(agents)},
                actor="ada",
                door="api",
                at=_NOW,
            ),
            SealedValue(key_id="unused", ciphertext=b"unused", nonce=b"unused"),
            SystemClock(),
        )
        store.engine.dispose()

    def retire(self, runner_id: str) -> None:
        """What a retire writes: the runner's ``retired`` fact."""
        resolver = self.host.infrastructure.resolver
        with resolver.get(IHostTransactions).begin() as transaction:
            host_get(self.host, HostStores).hosted_runners.append_fact(
                runner_id,
                HostedRunnerOp.RETIRED,
                HostingFact(actor=OPERATOR, door=CLI, at=_NOW),
                transaction=transaction.lock_set(keys=[hosting_lock()]),
            )

    def served(self) -> set[str]:
        return {runner.runner_id for runner in self.hosted.app.state.host_resolver.get(HostRunnerRegistry).served}

    def resolves(self, runner_id: str) -> int:
        """What a request under ``runner_id``'s prefix resolves to: ``200`` when served, else its refusal."""
        try:
            self.hosted.app.state.host_resolver.get(HostRunnerRegistry).resolve(runner_id)
        except HTTPException as exc:
            return exc.status_code
        return 200

    def sealed(self, runner_id: str) -> bool:
        return host_get(self.host, HostStores).hub_tokens.sealed(runner_id) is not None


def _boot(root: Path) -> tuple[HostConfig, HostProcess, HostedApp]:
    config = load_host_config(root)
    ready, halted = seed_runners(config, clock=SystemClock())
    assert not halted
    host = composition.build_host_process(config, store_hosts=True)
    hosted = build_hosted_app_over_process(
        config.host_view(),
        host,
        host_config=config,
        boot=ready,
        compose=RunnerCompose(publish=frozenset(built.id for built in ready)),
    )
    return config, host, hosted


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[_World]:
    url = f"sqlite:///{tmp_path / 'data' / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"')
    migrated_store_at(url)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(make_store(url, TEST_RUNNER_ID).connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, "runner-local", _NOW)
    )
    ticks = _Ticks()
    monkeypatch.setattr(loop_wiring, "tick", ticks)
    config, host, hosted = _boot(tmp_path)
    registration = _Registration()
    host_get(host, HostTickInForce[SubscriptionDeclaration]).hold(
        HostTick(registration=cast(Any, registration)),
        host_get(host, HostTickInForce[SubscriptionDeclaration]).subscriptions(),
    )
    world = _World(tmp_path, url, config, host, hosted, ticks, registration)
    try:
        yield world
    finally:
        world.hosted.runners.stop_all(mark=False)
        world.hosted.close()
        world.host.close()


def test_a_foreign_reconciler_leaves_claimed_runner_routes_and_token_alone(world: _World) -> None:
    original = _reconcile(world.hosted)
    assert original is not None
    root = HostRoot[Any, Any].attach(world.host.infrastructure, world.host, world.config, eager=())
    foreign = HostRunnerReconcile(
        original.roster,
        original.tokens,
        original.report,
        root.runners,
        original.source,
        RunnerStartFailures(),
    )
    with pytest.raises(RuntimeError, match="another root's runner set"):
        original.bind(world.hosted.start, root.runners)
    foreign.bind(world.hosted.start, root.runners)
    try:
        foreign.run()
        cast(Any, foreign)._failed(TEST_RUNNER_ID, RunnerStartFailed(TEST_RUNNER_ID, "compose", "collision"))
        assert not any(halted.id == TEST_RUNNER_ID for halted in host_get(world.host, HostRunnerRoster).halted)
        assert world.resolves(TEST_RUNNER_ID) == 200
        sealed = world.sealed(TEST_RUNNER_ID)
        world.retire(TEST_RUNNER_ID)
        foreign.run()
        assert world.resolves(TEST_RUNNER_ID) == 200
        assert world.sealed(TEST_RUNNER_ID) == sealed
    finally:
        root.close()


def test_the_hosted_app_serves_the_registered_hosted_runner_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'data' / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\nhub_url = "http://127.0.0.1:9"\nhost_token = "tok-host"')
    migrated_store_at(url)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    _, host, hosted = _boot(tmp_path)
    try:
        resolver = host.infrastructure.resolver
        reconcile = resolver.get(HostRunnerReconcile[Any, Any, Any] | None)
        service = resolver.get(HostedRunnerService | None)
        assert reconcile is not None and service is not None
        assert hosted.root.owner is host.infrastructure
        routes = hosted.app.state.host_resolver
        assert routes.get(RunnerStartFailures | None) is reconcile.failures is resolver.get(RunnerStartFailures)
        assert routes.get(HostedRunnerService | None) is service
        assert reconcile.runners is hosted.root.runners
        assert reconcile.start is hosted.start
        source = resolver.get(IHostedRunnerSource[BuiltRunner])
        assert reconcile.source is source is resolver.get(StoreHostedRunners)
        assert cast(StoreHostedRunners, source).seeder is resolver.get(HostedRunnerSeeder)
        assert resolver.get(HostedRunnerSeeder).host_settings is resolver.get(HostSettingsReader)
    finally:
        hosted.runners.stop_all(mark=False)
        hosted.close()
        host.close()


def test_a_runner_started_from_the_tick_seeds_over_the_hosts_own_reader_and_tokens(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add()
    built: list[type] = []
    for kind in (HostSettingsReader, HubTokens):
        init = kind.__init__

        def counting(self: Any, *args: Any, _init: Any = init, _kind: type = kind, **kwargs: Any) -> None:
            built.append(_kind)
            _init(self, *args, **kwargs)

        monkeypatch.setattr(kind, "__init__", counting)

    world.host_pass()

    assert world.served() == {TEST_RUNNER_ID, _ADDED}
    assert built == []


def test_an_added_runner_starts_at_the_next_tick_and_its_neighbour_keeps_ticking(world: _World) -> None:
    neighbour = world.stepper(TEST_RUNNER_ID)
    world.tick(TEST_RUNNER_ID)
    world.add()
    assert world.served() == {TEST_RUNNER_ID}

    world.host_pass()

    assert world.served() == {TEST_RUNNER_ID, _ADDED}
    assert world.stepper(TEST_RUNNER_ID) is neighbour
    world.tick(_ADDED)
    world.tick(TEST_RUNNER_ID)
    assert world.ticks.of(world.runner(TEST_RUNNER_ID)) == 2
    assert world.ticks.of(world.runner(_ADDED)) == 1
    assert world.built(_ADDED).config.name == "night-1"
    assert world.resolves(_ADDED) == 200


def test_starting_a_runner_from_the_tick_opens_no_engine(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add()
    opened: list[object] = []

    def counting(*args: Any, **kwargs: Any) -> Any:
        opened.append(args)
        return create_engine(*args, **kwargs)

    create_engine = store_engine.create_engine
    monkeypatch.setattr(store_engine, "create_engine", counting)

    world.host_pass()

    assert world.served() == {TEST_RUNNER_ID, _ADDED}
    assert opened == []


def test_a_runner_started_from_the_tick_reads_its_token_through_the_hosts_own_tokens(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add()
    readers: list[object] = []
    stored_token = host_seeding._stored_token  # pyright: ignore[reportPrivateUsage]

    def recording(entry: Any, tokens: Any, warn: Any) -> Any:
        readers.append(tokens)
        return stored_token(entry, tokens, warn)

    monkeypatch.setattr(host_seeding, "_stored_token", recording)

    world.host_pass()

    assert readers == [host_get(world.host, HubTokens)]
    assert readers == [world.host.infrastructure.resolver.get(HubTokens)]


def test_a_restart_runs_every_hosted_runner(world: _World) -> None:
    world.add()
    world.host_pass()
    world.hosted.close()
    world.host.close()

    world.config, world.host, world.hosted = _boot(world.root)

    assert world.served() == {TEST_RUNNER_ID, _ADDED}
    world.tick(_ADDED)
    world.tick(TEST_RUNNER_ID)


def test_a_runner_the_hub_released_is_told_so_before_its_first_tick(world: _World) -> None:
    seen: dict[str, object] = {}

    def report() -> None:
        # The host's one report falls between preparing the added runner and serving it.
        added = next((runner for runner in host_runners(world.host) if runner.runner_id == _ADDED), None)
        if added is not None:
            seen.setdefault("served", _ADDED in world.served())
            added.identity_verdict.stand(HostStanding.NOT_HELD, reason="not held under this host")

    world.registration.on_report = report
    world.add()

    world.host_pass()

    assert seen == {"served": False}
    assert world.runner(_ADDED).identity_verdict.standing() is HostStanding.NOT_HELD
    world.tick(_ADDED)
    assert world.ticks.of(world.runner(_ADDED)) == 1


def test_a_failing_start_is_retried_at_the_next_tick_while_its_neighbour_keeps_ticking(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    announce = RejectedTracingAnnouncement.announce
    failing = threading.Event()
    failing.set()

    def flaky(self: RejectedTracingAnnouncement) -> None:
        if failing.is_set():
            raise RuntimeError("outbound store unavailable")
        announce(self)

    monkeypatch.setattr(RejectedTracingAnnouncement, "announce", flaky)
    world.add()

    world.host_pass()

    reconcile = _reconcile(world.hosted)
    assert reconcile is not None
    failure = reconcile.failures.of(_ADDED)
    assert failure is not None and (failure.step, failure.error) == ("tracing", "outbound store unavailable")
    assert world.served() == {TEST_RUNNER_ID}
    assert [runner.runner_id for runner in host_runners(world.host)] == [TEST_RUNNER_ID]
    assert world.resolves(_ADDED) == 503
    assert "failed to start at tracing" in (host_get(world.host, HostReadiness).evaluate().detail or "")
    world.tick(TEST_RUNNER_ID)

    failing.clear()
    world.host_pass()

    assert reconcile.failures.of(_ADDED) is None
    assert "is halted" not in (host_get(world.host, HostReadiness).evaluate().detail or "")
    assert world.served() == {TEST_RUNNER_ID, _ADDED}
    world.tick(_ADDED)
    world.tick(TEST_RUNNER_ID)
    assert world.ticks.of(world.runner(TEST_RUNNER_ID)) == 2


def _bad_entry(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add(agents="many")


def _unopenable_token(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add()

    def refused() -> None:
        raise ConfigError("the host's key file cannot be read")

    monkeypatch.setattr(cast(Any, host_get(world.host, HubTokens))._keys, "opening", refused)


def _refusing_sealer(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add()

    def refused() -> None:
        raise ConfigError("the host's key variable is malformed")

    monkeypatch.setattr(cast(Any, host_get(world.host, HubTokens))._keys, "sealing", refused)


@pytest.mark.parametrize("spoil", [_bad_entry, _unopenable_token, _refusing_sealer])
def test_a_runner_its_seed_refuses_halts_while_its_neighbour_keeps_ticking(
    world: _World, monkeypatch: pytest.MonkeyPatch, spoil: Callable[[_World, pytest.MonkeyPatch], None]
) -> None:
    spoil(world, monkeypatch)

    world.host_pass()

    reconcile = _reconcile(world.hosted)
    assert reconcile is not None
    failure = reconcile.failures.of(_ADDED)
    assert failure is not None and failure.step == "seed"
    halted = next(runner for runner in host_get(world.host, HostRunnerRoster).halted if runner.id == _ADDED)
    assert halted.errors == (f"failed to start at seed: {failure.error}",)
    assert world.served() == {TEST_RUNNER_ID}
    world.tick(TEST_RUNNER_ID)
    assert world.ticks.of(world.runner(TEST_RUNNER_ID)) == 1


def test_a_runner_whose_row_no_key_opens_starts_with_the_warning_naming_its_remedy(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.add(sealed=False)

    world.host_pass()

    assert world.served() == {TEST_RUNNER_ID, _ADDED}
    assert (
        "warning: runner night-1 (rn_night1): its hub token in the host store does not open under the host's key "
        "(generation unused), so it refuses until its token is set again; set it with "
        "`winter-fleet runner token set --runner night-1`\n"
    ) in capsys.readouterr().out


def test_a_retire_drains_only_its_own_runner(world: _World) -> None:
    world.add()
    world.host_pass()
    resumes = {runner_id: _Resume() for runner_id in (TEST_RUNNER_ID, _ADDED)}
    for runner_id, resume in resumes.items():
        live = world.live(runner_id)
        live.resume = resume
        live.started_up = True
    added = world.live(_ADDED).child
    assert added is not None
    executor, client = added.resolver.get(SpawnerExecutor), added.resolver.get(RunnerIdentityTransport).client
    neighbour = world.stepper(TEST_RUNNER_ID)

    world.retire(_ADDED)
    world.host_pass()

    assert (resumes[_ADDED].shutdowns, resumes[TEST_RUNNER_ID].shutdowns) == (1, 0)
    assert world.served() == {TEST_RUNNER_ID}
    assert world.hosted.runners.get(_ADDED) is None
    assert executor._shutdown
    assert client.is_closed
    assert not world.sealed(_ADDED) and world.sealed(TEST_RUNNER_ID)
    assert RunnerIdentityStore(make_store(world.url, _ADDED).connections).runner_identity() is not None
    assert world.stepper(TEST_RUNNER_ID) is neighbour
    world.tick(TEST_RUNNER_ID)


def test_retiring_the_first_runner_leaves_the_host_page_served(world: _World) -> None:
    world.add()
    world.host_pass()

    world.retire(TEST_RUNNER_ID)
    world.host_pass()

    assert world.served() == {_ADDED}
    with TestClient(world.hosted.app) as client:
        assert client.get("/api/health").status_code == 200
        ready = client.get("/api/ready")
        assert ready.status_code == 200
        assert {item["runner_id"] for item in ready.json()["runners"]} == {_ADDED}
    assert world.resolves(TEST_RUNNER_ID) == 404
    assert world.resolves(_ADDED) == 200
    world.tick(_ADDED)


def test_a_hub_side_retirement_stops_the_runners_threads_in_the_tick_that_notices_it(world: _World) -> None:
    host = world.host

    def drivers(stepper: RunnerStepper) -> IRunnerDrivers:
        return runner_threads(host, stepper)

    world.hosted.start.serving(drivers=drivers, scratch=lambda _runner_id: None, said=lambda _note: None)
    live = world.live(TEST_RUNNER_ID)
    assert live.wired is not None
    live.drivers = world.hosted.start.drive(live.runner, live.wired)
    threads = cast(Any, live.drivers)
    assert threads.driver._thread.is_alive()

    def report() -> None:
        # The registration step's watch: the hub proved the runner retired.
        watch = world.host.infrastructure.resolver.get(IRunnerRetirements).of(TEST_RUNNER_ID)
        assert isinstance(watch, RetiredRunnerWatch)
        retirement = cast(HubNoticedRetirement, watch._retirement)  # pyright: ignore[reportPrivateUsage]
        retirement.record_retired()

    world.registration.on_report = report

    world.host_pass()

    assert not threads.driver._thread.is_alive()
    assert world.served() == set()
    assert host_get(host, HostStores).hosted_runners.retired() == {TEST_RUNNER_ID}
    assert not world.sealed(TEST_RUNNER_ID)


def _record_closes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Each runner child scope, wiring and host close as it happens, by runner id."""
    closed: list[tuple[str, str]] = []
    wired_type = cast(Any, runner_app)._WiredRunner
    close_wiring = wired_type.close
    close_child = cast(Any, HostRunnerSet).close_graph
    close_host = HostProcess.close

    def child(runners: Any, runner: RunnerProcess | None, opened: OwnedChild | None) -> None:
        close_child(runners, runner, opened)
        if opened is not None:
            closed.append(("child", opened.owner))

    def host(process: HostProcess) -> None:
        closed.append(("host", "host"))
        close_host(process)

    monkeypatch.setattr(HostRunnerSet, "close_graph", child)
    monkeypatch.setattr(HostProcess, "close", host)

    def wiring(wired: Any) -> None:
        closed.append(("wiring", wired.served.runner_id))
        close_wiring(wired)

    monkeypatch.setattr(wired_type, "close", wiring)
    return closed


def test_abandoning_a_start_that_failed_after_placement_closes_the_child_before_the_wiring(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(stepper: RunnerStepper) -> IRunnerDrivers:
        raise RuntimeError("no drivers")

    world.hosted.start.serving(drivers=refuse, scratch=lambda _runner_id: None, said=lambda _note: None)
    world.add()
    closed = _record_closes(monkeypatch)

    world.host_pass()

    assert world.served() == {TEST_RUNNER_ID}
    assert closed == [("child", _ADDED), ("wiring", _ADDED)]


def test_host_stop_closes_each_runners_child_before_its_wiring(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add()
    world.host_pass()
    closed = _record_closes(monkeypatch)

    world.hosted.runners.stop_all(mark=False)
    assert closed == []
    world.hosted.close()
    before_host_close = list(closed)
    world.host.close()

    for runner_id in (TEST_RUNNER_ID, _ADDED):
        assert [kind for kind, closed_id in before_host_close if closed_id == runner_id] == ["child", "wiring"]
    assert closed[len(before_host_close) :][0] == ("host", "host")


def test_a_failing_abandon_keeps_the_start_failure_and_its_sibling_still_starts(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def drivers(stepper: RunnerStepper) -> IRunnerDrivers:
        added = world.hosted.runners.get(_ADDED)
        if added is not None and added.wired is not None and added.wired.stepper is stepper:
            raise RuntimeError("no drivers")
        return NoDrivers()

    world.hosted.start.serving(drivers=drivers, scratch=lambda _runner_id: None, said=lambda _note: None)
    wired_type = cast(Any, runner_app)._WiredRunner
    close_wiring = wired_type.close

    def refusing(wired: Any) -> None:
        close_wiring(wired)
        if wired.served.runner_id == _ADDED:
            raise OSError("wiring would not close")

    monkeypatch.setattr(wired_type, "close", refusing)
    world.add()
    world.add("rn_night2", "night-2")

    with structlog.testing.capture_logs() as logs:
        world.host_pass()

    reconcile = _reconcile(world.hosted)
    assert reconcile is not None
    failure = reconcile.failures.of(_ADDED)
    assert failure is not None and (failure.step, failure.error) == ("serve", "no drivers")
    assert world.served() == {TEST_RUNNER_ID, "rn_night2"}
    assert world.resolves(_ADDED) == 503
    assert [
        entry["runner_id"] for entry in logs if entry["event"] == "closing a runner that failed to start also failed"
    ] == [_ADDED]


def _record_children(monkeypatch: pytest.MonkeyPatch) -> list[OwnedChild]:
    """Every runner child the host's runner set opens, in order."""
    opened: list[OwnedChild] = []
    open_child = composition.open_child

    def recording(parent: OwnedChild, **kwargs: Any) -> OwnedChild:
        child = open_child(parent, **kwargs)
        opened.append(child)
        return child

    monkeypatch.setattr(composition, "open_child", recording)
    return opened


def _closed(child: OwnedChild) -> bool:
    try:
        child.resolver.get(BuiltRunner)
    except ScopeClosed:
        return True
    return False


def test_a_drained_runners_sibling_keeps_serving_from_its_own_child(world: _World) -> None:
    world.add()
    world.host_pass()
    neighbour = world.live(TEST_RUNNER_ID)
    drained = world.live(_ADDED).child
    assert neighbour.child is not None and drained is not None

    world.retire(_ADDED)
    world.host_pass()

    assert _closed(drained)
    assert world.resolves(TEST_RUNNER_ID) == 200
    assert world.live(TEST_RUNNER_ID) is neighbour
    assert neighbour.child.resolver.get(RunnerProcess) is neighbour.runner
    assert neighbour.child.resolver.get(BuiltRunner).id == TEST_RUNNER_ID


@pytest.mark.parametrize("step", ["compose", "serve"])
def test_a_failed_start_leaves_no_open_child_and_the_next_reconcile_opens_a_new_one(
    world: _World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    failing = threading.Event()
    failing.set()
    if step == "compose":
        assembly = composition.RunnerHarnessAssembly.__init__

        def refusing_compose(self: Any, *args: Any, **kwargs: Any) -> None:
            if failing.is_set():
                raise RuntimeError("bad entry")
            assembly(self, *args, **kwargs)

        monkeypatch.setattr(composition.RunnerHarnessAssembly, "__init__", refusing_compose)
    else:

        def drivers(stepper: RunnerStepper) -> IRunnerDrivers:
            if failing.is_set():
                raise RuntimeError("no drivers")
            return NoDrivers()

        world.hosted.start.serving(drivers=drivers, scratch=lambda _runner_id: None, said=lambda _note: None)
    opened = _record_children(monkeypatch)
    world.add()

    world.host_pass()

    reconcile = _reconcile(world.hosted)
    assert reconcile is not None
    failure = reconcile.failures.of(_ADDED)
    assert failure is not None and failure.step == step
    assert len(opened) == 1 and _closed(opened[0])

    failing.clear()
    world.host_pass()

    assert world.served() == {TEST_RUNNER_ID, _ADDED}
    assert len(opened) == 2 and opened[1] is not opened[0] and not _closed(opened[1])
    assert world.live(_ADDED).child is opened[1]


def test_the_boot_publishes_each_runners_bundle_and_a_reconcile_start_publishes_none(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: dict[str, bool] = {}
    assembly = composition.RunnerHarnessAssembly.__init__

    def recording(self: Any, built: BuiltRunner, compose: composition.RunnerCompose, **kwargs: Any) -> None:
        published[built.id] = built.id in compose.publish
        assembly(self, built, compose, **kwargs)

    monkeypatch.setattr(composition.RunnerHarnessAssembly, "__init__", recording)
    world.add()
    world.host_pass()
    assert published == {_ADDED: False}
    world.hosted.close()
    world.host.close()

    world.config, world.host, world.hosted = _boot(world.root)

    assert published == {_ADDED: True, TEST_RUNNER_ID: True}


def test_served_runners_leave_out_a_runner_that_drains_mid_iteration(world: _World) -> None:
    world.add()
    world.host_pass()
    registry = world.hosted.root.owner.resolver.get(HostRunnerRegistry)

    each = _each_served(registry.current(), BuiltRunner)
    first = next(each)
    world.retire(_ADDED)
    world.host_pass()

    assert [(first[0].runner_id, first[1].id), *((served.runner_id, built.id) for served, built in each)] == [
        (TEST_RUNNER_ID, TEST_RUNNER_ID)
    ]


@inject_sync
def _probe_built(built: FromDishka[BuiltRunner]) -> dict[str, str]:
    return {"built": built.id}


def _drain_mid_request(request: Request) -> None:
    request.app.state.drain_mid_request(request.path_params["runner_id"])


@inject_sync
def _probe_built_after_drain(
    _drained: Annotated[None, Depends(_drain_mid_request)], built: FromDishka[BuiltRunner]
) -> dict[str, str]:
    return {"built": built.id}


def test_a_runner_drained_while_its_request_resolves_answers_the_withdrawn_404(world: _World) -> None:
    world.add()
    world.host_pass()

    def drain(runner_id: str) -> None:
        if runner_id == _ADDED and world.hosted.runners.get(_ADDED) is not None:
            world.retire(_ADDED)
            world.host_pass()

    world.hosted.app.state.drain_mid_request = drain
    mount_runner_probe(world.hosted.app, _probe_built_after_drain)
    with TestClient(world.hosted.app, raise_server_exceptions=False) as client:
        served = client.get(runner_prefix(TEST_RUNNER_ID) + PROBE_PATH)
        drained = client.get(runner_prefix(_ADDED) + PROBE_PATH)
        withdrawn = client.get(runner_prefix(_ADDED) + PROBE_PATH)

    assert (served.status_code, served.json()) == (200, {"built": TEST_RUNNER_ID})
    assert drained.status_code == 404
    assert drained.json() == withdrawn.json() == {"detail": f"no runner {_ADDED} on this host"}


def test_a_child_closing_during_the_identity_stamp_is_stamped_from_its_entry_not_answered_500(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add()
    world.host_pass()
    child = world.live(_ADDED).child
    assert child is not None
    expected = identity_stamp(world.runner(_ADDED).identity)()
    assert expected is not None
    stamps: list[Mapping[str, str] | None] = []
    stamping = host_get(world.host, IPlatformTracing).stamping

    def closing_stamping(stamp: SpanStamp) -> AbstractContextManager[None]:
        child.close()
        stamps.append(stamp())
        return stamping(stamp)

    monkeypatch.setattr(host_get(world.host, IPlatformTracing), "stamping", closing_stamping)
    mount_runner_probe(world.hosted.app, _probe_built)
    with TestClient(world.hosted.app, raise_server_exceptions=False) as client:
        response = client.get(runner_prefix(_ADDED) + PROBE_PATH)

    assert _closed(child)
    assert stamps == [expected]
    assert (response.status_code, response.json()) == (404, {"detail": f"no runner {_ADDED} on this host"})


def _reconcile(hosted: HostedApp) -> HostRunnerReconcile[Any, Any, Any] | None:
    """The host tick's reconcile of ``hosted``'s live runners, as its process scope resolves it."""
    return hosted.root.owner.resolver.get(HostRunnerReconcile[Any, Any, Any] | None)
