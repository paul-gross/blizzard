"""A journalled area added to the production host of one through its infrastructure's extend hook, the root attached
to it, and the fake runners, wiring and resume hooks that close in it."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import winter_fleet.runner.composition as composition
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.runner.composition import (
    HostProcess,
    RunnerCompose,
    build_host_of_one,
)
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.harness_set import HarnessAssemblyKey, HarnessSet
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_root import HostRoot
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.ports import (
    IRunnerDrivers,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerRoster,
    LiveRunner,
)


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

    def __init__(self, built: BuiltRunner, shared: HostResource, roster: HostRunnerRoster, journal: Journal) -> None:
        journal.note(f"built:{built.id}")
        self.built = built
        self.shared = shared
        self.roster = roster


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


class _NoHarnesses:
    """A harness assembly building no harness: each set it assembles is a placeholder."""

    def __init__(self, built: BuiltRunner, compose: RunnerCompose, **_inputs: object) -> None:
        self._key = HarnessAssemblyKey(values=(built.id,), binary_identities=(), bundle_source_identity=None)

    def first_key(self) -> HarnessAssemblyKey:
        return self._key

    def key_for(self, current: RunnerConfig) -> HarnessAssemblyKey:
        return self._key

    def active_harness_ids(self) -> frozenset[str]:
        return frozenset()

    def assemble(self, key: HarnessAssemblyKey, current: HarnessSet | None, active_ids: frozenset[str]) -> HarnessSet:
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
    host: HostProcess
    host_config: HostConfig
    root: HostRoot[FakeWiring, FakeResume]

    @property
    def roster(self) -> HostRunnerRoster:
        """The host's roster, which every root attached to its process scope shares."""
        return self.host.infrastructure.resolver.get(HostRunnerRoster)

    def attach(self) -> HostRoot[FakeWiring, FakeResume]:
        """Another root attached to the host's process scope, with a runner set of its own, as production attaches
        one; closing it closes only its own runners."""
        return HostRoot[FakeWiring, FakeResume].attach(self.host.infrastructure, self.host, self.host_config, eager=())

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
    config = SimpleNamespace(name=runner_id, root=_RIG_ROOT, hub_token="", hub_url="http://hub.invalid", flags={})
    return BuiltRunner(runner_id, cast("RunnerConfig", config))


#: Where every rig's host of one stands: its store is in memory, so nothing is written beneath it.
_RIG_ROOT = Path("host")


def host_rig(
    *,
    eager: tuple[Any, ...] = (RunnerResource,),
    extra: Callable[[RecordingRegistry], None] | None = None,
    owns: bool = True,
) -> Rig:
    """The production host of one over an in-memory store, its infrastructure extended with a journalled area, and a
    root attached to it as production attaches one — owning the process scope unless ``owns`` is false — whose
    runner children build ``eager`` as each opens; ``extra`` adds registrations before the build."""
    journal = Journal()

    def provide_journal() -> Journal:
        return journal

    def extend(registry: RecordingRegistry) -> None:
        registry.factory(provide_journal, lifetime=Lifetime.PROCESS)
        registry.resource(_open_host_resource, lifetime=Lifetime.PROCESS)
        registry.service(RunnerService, lifetime=Lifetime.RUNNER)
        registry.resource(_open_runner_resource, lifetime=Lifetime.RUNNER)
        if extra is not None:
            extra(registry)

    config = RunnerConfig(root=_RIG_ROOT, db_url="sqlite://")
    host_config = HostConfig(root=_RIG_ROOT, db_url=config.db_url)
    host = build_host_of_one(config, host_config, clock=SystemClock(), extend=extend)
    root = HostRoot[FakeWiring, FakeResume].attach(host.infrastructure, host, host_config, eager=eager, owns_owner=owns)
    return Rig(journal, host, host_config, root)
