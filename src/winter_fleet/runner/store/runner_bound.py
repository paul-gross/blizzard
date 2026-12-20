"""The store package's own types for registering runner-bound stores: a runner's bound connections and binding, and
what a caller that names its runner builds settings stores through.

A registration resolves by annotation and the host owns the runner-bound adapters for the process, so a runner's
bound instance needs a role of its own. :class:`RunnerSettingsAdapters` and :class:`RunnerLeaseRecords` serve any
runner asked."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from winter_fleet.foundation.roles import adapter_model, collaborator
from winter_fleet.runner.hosting.ports import AdmittedRunner, IWriteAdmittedIdentity, IWriteAdmittedSettings
from winter_fleet.runner.hub.identity import IRunnerIdentityStore
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.settings.ports import IWriteRunnerSettings
from winter_fleet.runner.store.scoped import RunnerStoreConnections


class RunnerBoundConnections(RunnerStoreConnections):
    """One runner's connections over the host's engine, bound to it from construction."""


@adapter_model
@dataclass(frozen=True)
class RunnerStoreBinding:
    """The runner a runner scope's stores are bound to."""

    runner_id: str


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
class AdmittedRunners:
    """The identity and settings repositories of whichever runner the hub mints or joins, bound to it, built per call
    over the host's engine."""

    build: Callable[[str], tuple[IWriteAdmittedIdentity, IWriteAdmittedSettings]]

    def of(self, runner_id: str) -> AdmittedRunner:
        identity, settings = self.build(runner_id)
        return AdmittedRunner(identity=identity, settings=settings)
