"""The store package's own types for registering runner-bound stores: a runner's bound connections and binding, and
what a caller that names its runner builds settings stores through.

A registration resolves by annotation and the host owns these adapters for the process, so a runner's bound instance
needs a role of its own. :class:`RunnerSettingsAdapters` and :class:`RunnerLeaseRecords` serve any runner asked."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from blizzard.foundation.clock import IClock
from blizzard.foundation.roles import adapter_model, collaborator
from blizzard.runner.hosting.ports import IRunnerAdmission
from blizzard.runner.hub.identity import IRunnerIdentityStore
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.settings.ports import IWriteRunnerSettings
from blizzard.runner.store.scoped import RunnerStoreConnections


class RunnerBoundConnections(RunnerStoreConnections):
    """One runner's connections over the host's engine, bound to it from construction."""


@adapter_model
@dataclass(frozen=True)
class RunnerStoreBinding:
    """The runner a runner scope's stores are bound to."""

    runner_id: str


@dataclass(frozen=True)
class SettingsSeedClock:
    """The wall clock the settings a caller seeds for a named runner are stamped by, apart from the host's clock."""

    clock: IClock


@collaborator
@dataclass(frozen=True)
class RunnerSettingsAdapters:
    """The identity and settings adapters bound to one runner, built per call over the host's engine."""

    build: Callable[[str], tuple[IRunnerIdentityStore, IWriteRunnerSettings]]

    def stores(self, runner_id: str) -> tuple[IRunnerIdentityStore, IWriteRunnerSettings]:
        return self.build(runner_id)


@collaborator
@dataclass(frozen=True)
class RunnerLeaseRecords:
    """The lease-record reads bound to whichever runner a caller names, built per call over the host's engine."""

    build: Callable[[str], IReadChunkLeaseRepository]

    def of(self, runner_id: str) -> IReadChunkLeaseRepository:
        return self.build(runner_id)


@collaborator
@dataclass(frozen=True)
class RunnerAdmissions:
    """The admission of whichever runner the hub mints, bound to it, built per call over the host's engine."""

    admit: Callable[[str], IRunnerAdmission]

    def admission(self, runner_id: str) -> IRunnerAdmission:
        return self.admit(runner_id)
