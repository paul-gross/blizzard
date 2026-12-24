"""The host tick takes the host's workspace and subscription records up with no restart: a moved workspace rebuilds
the one registry every reader holds, over locks that outlive the rebuild; a retired workspace finishes what it holds
and takes no new acquisition; a retired subscription leaves its runner running as though it named none; and a
binding the host does not serve halts no runner but refuses its next settings write."""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import winter_fleet.runner.composition as composition
import winter_fleet.runner.host_pass as host_pass
import winter_fleet.runner.loop_wiring as loop_wiring
from tests.support.composed_host import host_get, host_runners, runner_child, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_WORKSPACE_ID
from tests.support.loop_roots import workspaces_of
from tests.support.marks import mark_images
from tests.support.runner_fakes import FakeProvider, migrated_store_at
from tests.support.runner_units import bound_runner_id, transactions_over
from tests.support.seeded_host import seeded_host
from winter_fleet.foundation.clock import IClock, SystemClock
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid
from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.runner import host_records_live
from winter_fleet.runner.app import HostedApp
from winter_fleet.runner.composition import HostProcess
from winter_fleet.runner.config import ProjectBinding, SubscriptionDeclaration
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.environments.factory import HeldIds, WorkspaceLaunch, WorkspaceSettings
from winter_fleet.runner.environments.provider import AcquiredEnvironment, IWorkspaceProvider
from winter_fleet.runner.environments.workspaces import HostWorkspaces
from winter_fleet.runner.host_records.service import HostRecordService
from winter_fleet.runner.host_records_live import (
    HostRecordsReconcile,
    host_record_services,
    subscription_record_service,
    workspace_record_service,
)
from winter_fleet.runner.host_settings_reader import HostSettingsInForce, HostSettingsReader
from winter_fleet.runner.hosting.retirement import RetirementNotices
from winter_fleet.runner.hub.client import HostReport, IHostReportSource
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.host_tick import HostTickInForce
from winter_fleet.runner.loop.step_passes import HostPassStepper
from winter_fleet.runner.settings.authoring import RunnerSettingsAuthoring
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.stores import HostStores, RunnerStores
from winter_fleet.runner.throttle.gate import ThrottleGate
from winter_fleet.runner.usage.repository import IWriteExternalUsageAttemptRepository

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")

_HOME = TEST_WORKSPACE_ID
_SUBSCRIPTION = '[[subscription]]\nslug = "team"\nname = "Team"\nprovider = "anthropic"\n'


@dataclass
class _Providers:
    """Every provider the host builds, in build order, each over a one-environment pool under its root."""

    built: list[tuple[str, FakeProvider]] = field(default_factory=list[tuple[str, FakeProvider]])
    settings: list[WorkspaceSettings] = field(default_factory=list[WorkspaceSettings])

    def build(
        self, settings: WorkspaceSettings, *, launch: WorkspaceLaunch, held_ids: HeldIds = None
    ) -> IWorkspaceProvider:
        del launch, held_ids
        provider = FakeProvider({"e1": f"{settings.workspace_root}/e1"}, spawn_root=settings.workspace_root)
        self.built.append((settings.workspace_root, provider))
        self.settings.append(settings)
        return provider


@dataclass
class _Host:
    process: HostProcess
    app: HostedApp
    providers: _Providers

    def records(self, kind: RecordKind) -> HostRecordService:
        reader = self.process.infrastructure.resolver.get(HostSettingsReader)
        stores = host_get(self.process, HostStores)
        return host_record_services(
            workspace_record_service(reader, stores.workspaces, SystemClock(), transactions_over(stores.workspaces)),
            subscription_record_service(
                reader, stores.subscriptions, SystemClock(), transactions_over(stores.subscriptions)
            ),
        )[kind]

    @property
    def workspaces(self) -> HostWorkspaces:
        return self.process.infrastructure.resolver.get(HostWorkspaces)

    def report(self) -> HostReport:
        return self.process.infrastructure.resolver.get(IHostReportSource).report()

    def tick(self) -> None:
        stepper = self.app.root.owner.resolver.get(HostPassStepper)
        assert stepper is not None
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED

    def context(self) -> LoopContext:
        return self.app.steppers[0]._context()  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> _Providers:
    built = _Providers()
    monkeypatch.setattr(host_records_live, "build_workspace_provider", built.build)
    return built


def _host(tmp_path: Path, providers: _Providers, *, top: str = "", runner: str = "") -> Generator[_Host]:
    with seeded_host(
        tmp_path,
        top=top,
        workspace=f'root = "{tmp_path / "home"}"',
        runner=runner,
        projects=f'[{{ project = "p", workspace = "{_HOME}" }}]',
    ) as (process, app):
        yield _Host(process, app, providers)


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, providers: _Providers) -> Generator[_Host]:
    yield from _host(tmp_path, providers)


def _edit(service: HostRecordService, key: str, **sets: object) -> None:
    record = service.held(key)
    service.edit(record, sets, frozenset(), if_match=record.revision, actor="test", door="api")


def _retire(service: HostRecordService, key: str) -> None:
    service.retire(service.held(key), actor="test", door="api")


def _try_lock(host: _Host, workspace_id: str) -> bool:
    outcome: list[bool] = []

    def attempt() -> None:
        with host.workspaces.try_acquisition_lock(workspace_id) as taken:
            outcome.append(taken)

    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join(5)
    return outcome[0]


def test_a_workspace_repointed_between_two_acquisitions_hands_both_the_one_lock(host: _Host, tmp_path: Path) -> None:
    before = host.workspaces.provider(_HOME)
    with host.workspaces.try_acquisition_lock(_HOME) as taken:
        assert taken
        _edit(host.records(RecordKind.WORKSPACE), _HOME, root=str(tmp_path / "moved"))
        host.tick()
        after = host.workspaces.provider(_HOME)
        assert after is not before and after is not None
        assert after.spawn_root() == str(tmp_path / "moved")
        # An acquisition through the replacement waits on the lock the one through the replaced provider holds.
        assert _try_lock(host, _HOME) is False
    assert _try_lock(host, _HOME) is True


def test_an_unmoved_workspace_keeps_its_provider_across_a_rebuild(host: _Host, tmp_path: Path) -> None:
    host.tick()
    before = host.workspaces.provider(_HOME)
    host.records(RecordKind.WORKSPACE).create("ws-b", {"root": str(tmp_path / "b")}, actor="test", door="api")
    host.tick()
    assert host.workspaces.provider(_HOME) is before


def test_a_held_environment_is_released_through_the_rebuilt_provider(host: _Host, tmp_path: Path) -> None:
    runner = host_runners(host.process)[0]
    release = EnvironmentRelease(runner_get(runner, RunnerStores).environments, SystemClock(), workspaces_of(runner))
    _edit(host.records(RecordKind.WORKSPACE), _HOME, root=str(tmp_path / "moved"))
    host.tick()
    release.release_binding("chunk-1", _HOME, [AcquiredEnvironment(environment_id="e1", workdir="/x")])
    (old_root, old), (new_root, new) = host.providers.built[0], host.providers.built[-1]
    assert (old_root, new_root) == (str(tmp_path / "home"), str(tmp_path / "moved"))
    assert (old.released, new.released) == ([], ["e1"])


def test_every_reader_sees_a_created_workspace_at_the_next_tick(host: _Host, tmp_path: Path) -> None:
    root = str(tmp_path / "b")
    host.records(RecordKind.WORKSPACE).create("ws-b", {"root": root}, actor="test", door="api")
    client = TestClient(host.app.app)
    served = {w["workspace_id"] for w in client.get("/api/host/environments").json()["workspaces"]}
    assert "ws-b" not in served and host.workspaces.provider("ws-b") is None

    host.tick()

    served = {w["workspace_id"] for w in client.get("/api/host/environments").json()["workspaces"]}
    assert served == {_HOME, "ws-b"}
    ctx = host.context()
    assert ctx.workspaces.spawn_root("ws-b") == root
    assert ctx.free_environments.has_free_environment("ws-b")
    assert ctx.workspaces.environment_workdirs()["ws-b"] == {"e1": f"{root}/e1"}
    # The spawn-root health probes run over the bound workspaces' roots, read through the same holder.
    reader = runner_child(host_runners(host.process)[0]).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    rebound = dataclasses.replace(reader.snapshot_pair()[1], bindings=(ProjectBinding("q", "ws-b"),))
    assert composition.bound_spawn_roots(rebound, host.workspaces) == (root,)
    report = host.report()
    assert [w.workspace_id for w in report.workspaces] == [_HOME, "ws-b"]
    assert [w.claim_limit for w in report.workspaces] == [1, 1]


def test_workspace_write_refuses_a_multi_environment_provider_without_spawn_root(host: _Host) -> None:
    with pytest.raises(SettingsInvalid, match="shared spawn root"):
        host.records(RecordKind.WORKSPACE).create("ws-b", {"envs": ["a", "b"]}, actor="test", door="api")


def test_a_host_with_no_workspace_runs_and_claims_nothing(host: _Host, monkeypatch: pytest.MonkeyPatch) -> None:
    _retire(host.records(RecordKind.WORKSPACE), _HOME)
    host.tick()
    seen: list[LoopContext] = []
    monkeypatch.setattr(loop_wiring, "tick", seen.append)

    assert host.app.steppers[0].request().outcome is SweepPassOutcome.COMPLETED

    (ctx,) = seen
    assert host.workspaces.ids() == ()
    assert ctx.workspaces.acquisition_provider(_HOME) is None
    assert not ctx.free_environments.has_free_environment(_HOME)
    report = host.report()
    assert report.workspaces == ()
    served = TestClient(host.app.app).get("/api/host/environments").json()["workspaces"]
    assert served == []


def test_a_failed_workspace_rebuild_keeps_the_workspaces_in_force_and_retries(
    host: _Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.tick()
    before = host.workspaces.current()
    host.records(RecordKind.WORKSPACE).create("ws-b", {"root": str(tmp_path / "b")}, actor="test", door="api")

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("cannot rebuild")

    with monkeypatch.context() as patch:
        patch.setattr(host_records_live, "build_workspaces", fail)
        host.tick()
    assert host.workspaces.current() is before

    host.tick()
    assert host.workspaces.ids() == (_HOME, "ws-b")


def test_a_host_with_no_subscriptions_samples_nothing(host: _Host) -> None:
    host.tick()
    tick = host_get(host.process, HostTickInForce[SubscriptionDeclaration]).current()
    assert host_get(host.process, HostTickInForce[SubscriptionDeclaration]).subscriptions() == ()
    assert tick.external_usage_sample is None and tick.credential_renewal is None


def test_a_workspace_retired_on_a_running_host_is_retired_before_its_runners_are_reconciled(
    host: _Host, tmp_path: Path
) -> None:
    service = host.records(RecordKind.WORKSPACE)
    service.create("ws-b", {"root": str(tmp_path / "b")}, actor="test", door="api")
    host.tick()
    _retire(service, "ws-b")
    seen: list[tuple[bool, bool]] = []

    def observe() -> None:
        workspaces = host.workspaces
        seen.append((workspaces.acquisition_provider("ws-b") is None, workspaces.provider("ws-b") is not None))

    resolver = host.process.infrastructure.resolver
    stepper = host_pass.host_pass_stepper(
        host_get(host.process, HostTickInForce[SubscriptionDeclaration]),
        clock=host_get(host.process, IClock),
        settings=resolver.get(HostSettingsInForce),
        records=resolver.get(HostRecordsReconcile),
        retirements=host_get(host.process, RetirementNotices),
        reconcile=observe,
    )
    assert stepper.request().outcome is SweepPassOutcome.COMPLETED

    assert seen[0] == (True, True)


def test_a_workspace_retired_before_boot_is_retired_before_any_runner_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, providers: _Providers
) -> None:
    migrated_store_at(f"sqlite:///{tmp_path / 'runner.db'}")  # a boot reconciles only a store at head
    for host in _host(tmp_path, providers):
        service = host.records(RecordKind.WORKSPACE)
        service.create("ws-b", {"root": str(tmp_path / "b")}, actor="test", door="api")
        _retire(service, "ws-b")

    booted = composition.build_host_process(load_host_config(tmp_path))
    try:
        workspaces = booted.infrastructure.resolver.get(HostWorkspaces)
        assert host_runners(booted) == ()
        assert workspaces.acquisition_provider("ws-b") is None
        assert workspaces.provider("ws-b") is not None
    finally:
        booted.close()


def test_a_retired_workspace_refuses_its_runners_next_write_while_the_other_binding_claims_and_the_held_chunk_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, providers: _Providers
) -> None:
    for host in _host(tmp_path, providers, top=f'[[workspace]]\nid = "ws-b"\nroot = "{tmp_path / "b"}"'):
        runner = host_runners(host.process)[0]
        reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        authoring = RunnerSettingsAuthoring(
            reader,
            runner_get(runner, RunnerStores).settings,
            HOST_REGISTRY,
            transactions_over(runner_get(runner, RunnerStores).settings),
            bound_runner_id(runner_get(runner, RunnerStores).settings),
            mark_images(),
        )
        both = [{"project": "p", "workspace": _HOME}, {"project": "q", "workspace": "ws-b"}]
        authoring.edit(
            {"projects": both},
            frozenset(),
            if_match=runner_get(runner, RunnerStores).settings.snapshot().revision,
            door="api",
            actor="t",
        )

        # A chunk holds ws-b's one environment before the retirement.
        host.tick()
        b_root = str(tmp_path / "b")
        runner_get(runner, RunnerStores).environments.record_binding(
            chunk_id="chunk-b",
            environment_id="e1",
            workdir=f"{b_root}/e1",
            bound_at=datetime.now(UTC),
            workspace_id="ws-b",
        )

        _retire(host.records(RecordKind.WORKSPACE), "ws-b")
        host.tick()
        held_b = host.workspaces.provider("ws-b")

        with pytest.raises(SettingsInvalid) as refused:
            authoring.edit(
                {"agents": 2},
                frozenset(),
                if_match=runner_get(runner, RunnerStores).settings.snapshot().revision,
                door="api",
                actor="t",
            )
        assert "ws-b" in str(refused.value.errors)
        ctx = host.context()
        assert ctx.free_environments.has_free_environment(_HOME)
        assert not ctx.free_environments.has_free_environment("ws-b")
        assert ctx.workspaces.acquisition_provider("ws-b") is None
        # The chunk held there stays under ws-b, and finishes there: its environment goes back to ws-b's pool.
        assert ctx.workspaces.held("ws-b", (_HOME, "ws-b")) == "ws-b"
        assert held_b is not None and isinstance(held_b, FakeProvider) and held_b.spawn_root() == b_root
        ctx.env_release.release_binding("chunk-b", "ws-b", [AcquiredEnvironment(environment_id="e1", workdir="/x")])
        assert held_b.released == ["e1"]
        assert [b.chunk_id for b in runner_get(runner, RunnerStores).environments.held_bindings()] == []

        fixed = [{"project": "p", "workspace": _HOME}]
        authoring.edit(
            {"projects": fixed},
            frozenset(),
            if_match=runner_get(runner, RunnerStores).settings.snapshot().revision,
            door="api",
            actor="t",
        )


def test_an_edit_to_a_retired_workspace_rebuilds_the_provider_it_releases_through(host: _Host, tmp_path: Path) -> None:
    runner = host_runners(host.process)[0]
    release = EnvironmentRelease(runner_get(runner, RunnerStores).environments, SystemClock(), workspaces_of(runner))
    service = host.records(RecordKind.WORKSPACE)
    service.create("ws-b", {"root": str(tmp_path / "b")}, actor="test", door="api")
    host.tick()
    _retire(service, "ws-b")
    host.tick()
    retired = host.workspaces.provider("ws-b")

    _edit(service, "ws-b", root=str(tmp_path / "b-moved"))
    host.tick()

    moved = host.workspaces.provider("ws-b")
    assert moved is not retired and moved is not None
    assert moved.spawn_root() == str(tmp_path / "b-moved")
    assert host.workspaces.acquisition_provider("ws-b") is None
    release.release_binding("chunk-b", "ws-b", [AcquiredEnvironment(environment_id="e1", workdir="/x")])
    assert isinstance(moved, FakeProvider) and moved.released == ["e1"]


def test_a_retired_subscription_leaves_its_runner_unthrottled_by_it_and_declaring_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, providers: _Providers
) -> None:
    runner = 'subscription = "team"\n[runner.throttle.pace]\n'
    for host in _host(tmp_path, providers, top=_SUBSCRIPTION, runner=runner):
        ctx = host.context()
        assert ctx.config.subscription == "team" and [s.slug for s in ctx.subscriptions] == ["team"]
        # Unsampled, its pace says no.
        assert not ThrottleGate(ctx).verdict().admits_claim
        assert (
            host_get(host.process, HostTickInForce[SubscriptionDeclaration]).current().external_usage_sample is not None
        )
        sampled_at = datetime.now(UTC)
        runner_get(host_runners(host.process)[0], IWriteExternalUsageAttemptRepository).record_external_usage_attempt(
            slug="team", sampled_at=sampled_at, payload=None, report_kind="", report_payload=""
        )

        _retire(host.records(RecordKind.SUBSCRIPTION), "team")
        host.tick()

        ctx = host.context()
        assert ctx.config.subscription is None and ctx.subscriptions == ()
        # No subscription's usage throttles it: its pace is not asked.
        assert ThrottleGate(ctx).verdict().levers == ()
        assert host_get(host.process, HostTickInForce[SubscriptionDeclaration]).subscriptions() == ()
        assert host_get(host.process, HostTickInForce[SubscriptionDeclaration]).current().external_usage_sample is None
        assert TestClient(host.app.app).get("/api/host/subscriptions").json()["items"] == []
        report = host.report()
        assert report.subscriptions == ()
        # Its samples stay.
        assert host_get(host.process, HostStores).external_usage.last_external_usage_attempt_at("team") == sampled_at

        host.records(RecordKind.SUBSCRIPTION).enable(
            host.records(RecordKind.SUBSCRIPTION).held("team"), actor="test", door="api"
        )
        host.tick()
        assert host.context().config.subscription == "team"
        assert (
            host_get(host.process, HostTickInForce[SubscriptionDeclaration]).current().external_usage_sample is not None
        )


def test_failed_subscription_pass_rebuild_keeps_old_state_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, providers: _Providers
) -> None:
    for host in _host(tmp_path, providers, top=_SUBSCRIPTION):
        old_tick = host_get(host.process, HostTickInForce[SubscriptionDeclaration]).current()
        old_subscriptions = host_get(host.process, HostTickInForce[SubscriptionDeclaration]).subscriptions()
        _retire(host.records(RecordKind.SUBSCRIPTION), "team")

        def fail(*args: object, **kwargs: object) -> None:
            raise RuntimeError("cannot rebuild")

        with monkeypatch.context() as patch:
            patch.setattr(host_records_live, "sample_pass", fail)
            host.tick()
        assert host_get(host.process, HostTickInForce[SubscriptionDeclaration]).current() is old_tick
        assert host_get(host.process, HostTickInForce[SubscriptionDeclaration]).subscriptions() == old_subscriptions

        host.tick()
        assert host_get(host.process, HostTickInForce[SubscriptionDeclaration]).subscriptions() == ()
        assert host_get(host.process, HostTickInForce[SubscriptionDeclaration]).current().external_usage_sample is None


@pytest.mark.parametrize("key", ["git_timeout_seconds", "winter_timeout_seconds"])
def test_a_written_timeout_rebuilds_only_its_workspaces_provider(host: _Host, tmp_path: Path, key: str) -> None:
    host.records(RecordKind.WORKSPACE).create("ws-b", {"root": str(tmp_path / "b")}, actor="test", door="api")
    host.tick()
    home, other = host.workspaces.provider(_HOME), host.workspaces.provider("ws-b")

    _edit(host.records(RecordKind.WORKSPACE), _HOME, **{key: 45.0})
    host.tick()

    assert host.workspaces.provider(_HOME) is not home
    assert host.workspaces.provider("ws-b") is other
    assert getattr(host.providers.settings[-1], key) == 45.0
