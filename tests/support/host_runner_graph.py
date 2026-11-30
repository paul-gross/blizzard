"""A test-owned runner graph over the real host root, and the fake runners, wiring and resume hooks that close in it."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import blizzard.runner.composition as composition
from blizzard.foundation.flags import FlagRegistry
from blizzard.foundation.platform_tracing.handle import DisabledPlatformTracing, IPlatformTracing
from blizzard.foundation.registry.interface import Lifetime
from blizzard.foundation.registry.internal.recording import RecordingRegistry
from blizzard.foundation.registry.legacy import LegacyRegistry
from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.foundation.store.readiness import Readiness
from blizzard.runner.composition import (
    HostProcess,
    HostRunnerRoster,
    IRunnerDrivers,
    LiveRunner,
    RunnerCompose,
    RunnerProcess,
)
from blizzard.runner.config import RunnerConfig
from blizzard.runner.harness.harness_set import HarnessAssemblyKey, HarnessSet
from blizzard.runner.host_config import BuiltRunner, HaltedRunner, HostConfig
from blizzard.runner.host_root import HostRoot, register_host
from blizzard.runner.hosting.retirement import RetirementNotices
from blizzard.runner.tracing.internal.runner_export import RunnerTraceExportFactory
from blizzard.runner.tracing.runner_export import RunnerTraceExport, RunnerTraceOptions


@dataclass
class Journal:
    """What opened and closed, in order."""

    entries: list[str] = field(default_factory=list[str])
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def note(self, entry: str) -> None:
        with self._lock:
            self.entries.append(entry)

    def of(self, runner_id: str) -> list[str]:
        return [entry for entry in self.entries if entry.endswith(f":{runner_id}")]


class HostResource:
    """A process-lifetime resource of the test's graph."""


class RunnerService:
    """A runner-lifetime service; its constructions are noted."""

    def __init__(self, built: BuiltRunner, shared: HostResource, host: HostProcess, journal: Journal) -> None:
        journal.note(f"built:{built.id}")
        self.built = built
        self.shared = shared
        self.host = host


class RunnerResource:
    """A runner-lifetime resource whose finalizer is the child's closure."""


def _open_host_resource(journal: Journal) -> Iterator[HostResource]:
    try:
        yield HostResource()
    finally:
        journal.note("close:host-resource")


def _open_runner_resource(built: BuiltRunner, journal: Journal) -> Iterator[RunnerResource]:
    try:
        yield RunnerResource()
    finally:
        journal.note(f"child:{built.id}")


class _UnreadyStore:
    """A store whose readiness never seeds a runner's identity."""

    def evaluate(self) -> Readiness:
        return Readiness(ready=False, store_reachable=False, store_revision=None, expected_revision=None)


class _NoHubTokens:
    """Sealed hub tokens holding no runner's row."""

    def revision(self, runner_id: str) -> int | None:
        return None


class _NoTraceExports:
    """A trace export factory whose runners export nothing."""

    def build(self, options: RunnerTraceOptions) -> RunnerTraceExport:
        return RunnerTraceExport(None)


def _lent(dependency_type: object) -> object:
    """What the borrowed host's own scope lends a stand-in graph: trace exports that export nothing, and nothing
    else a journalled runner reads."""
    return _NoTraceExports() if dependency_type is RunnerTraceExportFactory else object()


class _NoHarnesses:
    """A harness assembly building no harness: each set it assembles is a placeholder."""

    def __init__(self, built: BuiltRunner, compose: RunnerCompose, **_inputs: object) -> None:
        self._key = HarnessAssemblyKey(values=(built.id,), binary_identities=(), bundle_source_identity=None)

    def first_key(self) -> HarnessAssemblyKey:
        return self._key

    def key_for(self, current: RunnerConfig) -> HarnessAssemblyKey:
        return self._key

    def assemble(self, key: HarnessAssemblyKey, current: HarnessSet | None) -> HarnessSet:
        return cast("HarnessSet", object())


def no_harnesses(
    monkeypatch: pytest.MonkeyPatch, composing: Callable[[str, object], object] = lambda _runner_id, _assembly: None
) -> None:
    """Compose each runner on the rig's borrowed host with no harness, calling ``composing`` with its id and its
    harness assembly as its child opens, ahead of its runner."""

    class _Composing(_NoHarnesses):
        def __init__(self, built: BuiltRunner, compose: RunnerCompose, **inputs: object) -> None:
            composing(built.id, self)
            super().__init__(built, compose, **inputs)

    monkeypatch.setattr(composition, "RunnerHarnessAssembly", _Composing)


@dataclass
class Borrowed:
    """The host the root borrows: only what the runner set reads and writes, and a close it must never call."""

    journal: Journal
    runners: tuple[RunnerProcess, ...] = ()
    halted: tuple[HaltedRunner, ...] = ()
    runner_roster: HostRunnerRoster = field(default_factory=HostRunnerRoster)

    @property
    def clock(self) -> object:
        return object()

    @property
    def engine(self) -> object:
        return object()

    @property
    def host_stores(self) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(usage_limits=object(), hosted_runners=object())

    readiness: object = field(default_factory=lambda: _UnreadyStore())
    hub_tokens: object = field(default_factory=lambda: _NoHubTokens())
    flag_registry: FlagRegistry = field(default_factory=FlagRegistry)
    events: None = None
    platform_tracing: IPlatformTracing = field(default_factory=DisabledPlatformTracing)
    retirements: RetirementNotices = field(default_factory=RetirementNotices)
    children: object = field(default_factory=object)
    process: object = field(default_factory=object)
    monotonic_clock: object = field(default_factory=object)
    zone: object = field(default_factory=object)
    host_registration: object = field(default_factory=object)
    tick_in_force: object = field(default_factory=object)
    telemetry_receiver: object = field(default_factory=object)
    tool_profile: object = field(default_factory=object)
    #: The host scope a stand-in graph reads its lent workspaces, settings in force and trace export factory from.
    infrastructure: object = field(default_factory=lambda: SimpleNamespace(resolver=SimpleNamespace(get=_lent)))

    def close(self) -> None:
        self.journal.note("close:borrowed-host")


@dataclass
class FakeRunner:
    runner_id: str


@dataclass
class FakeWiring:
    runner_id: str
    journal: Journal

    def quiesce(self) -> None:
        return None

    def close(self) -> None:
        self.journal.note(f"wiring:{self.runner_id}")


class FakeResume:
    def on_startup(self) -> int:
        return 0

    def recover_takeovers(self) -> int:
        return 0

    def reconcile_sessions(self) -> int:
        return 0

    def on_shutdown(self) -> int:
        return 0


@dataclass
class Rig:
    journal: Journal
    host: Borrowed
    root: HostRoot[FakeWiring, FakeResume]

    def open(self, runner_id: str) -> OwnedChild:
        child = self.root.runners.open_runner(built_runner(runner_id))
        assert child is not None
        return child

    def place(self, runner_id: str, drivers: IRunnerDrivers | None = None) -> OwnedChild:
        """One served runner over a child of its own."""
        child = self.open(runner_id)
        runner = cast("RunnerProcess", FakeRunner(runner_id))
        wired = FakeWiring(runner_id, self.journal)
        self.root.runners.place(LiveRunner(runner, FakeResume(), wired=wired, drivers=drivers, child=child))
        return child


def built_runner(runner_id: str) -> BuiltRunner:
    """``runner_id`` over the config fields its hub collaborators read."""
    config = SimpleNamespace(name=runner_id, root=Path("host"), hub_token="", hub_url="http://hub.invalid", flags={})
    return BuiltRunner(runner_id, cast("RunnerConfig", config))


def host_rig(
    *,
    eager: tuple[type[Any], ...] = (RunnerResource,),
    extra: Callable[[RecordingRegistry], None] | None = None,
) -> Rig:
    """The host root over a journalled graph; ``extra`` adds registrations before the build."""
    journal = Journal()
    registry = LegacyRegistry()
    register_host(registry)

    def provide_journal() -> Journal:
        return journal

    registry.factory(provide_journal, lifetime=Lifetime.PROCESS)
    registry.resource(_open_host_resource, lifetime=Lifetime.PROCESS)
    registry.service(RunnerService, lifetime=Lifetime.RUNNER)
    registry.resource(_open_runner_resource, lifetime=Lifetime.RUNNER)
    if extra is not None:
        extra(registry)
    host = Borrowed(journal)
    root = HostRoot[FakeWiring, FakeResume].open(
        registry, cast("HostProcess", host), cast("HostConfig", object()), eager=eager
    )
    return Rig(journal, host, root)
