"""The offline verbs' reach into whole runner store files by URL: each call opens its engines over the store wiring's
constructors and disposes of them before it returns, so a verb holds no store open between its steps."""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from dataclasses import dataclass

from sqlalchemy import Engine

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.harness.workspace_prompts import IReadWorkspacePromptRepository
from winter_fleet.runner.host_records.ports import IReadHostRecordRepository
from winter_fleet.runner.hosting.ports import IReadRunnerNames
from winter_fleet.runner.hub.host_identity import HostIdentity
from winter_fleet.runner.hub.sealed_tokens import SealedHubToken
from winter_fleet.runner.hub.served_projects import ServedProjectsAnswer
from winter_fleet.runner.settings.ports import IReadHostPassSnapshot, IReadHostSettings
from winter_fleet.runner.store import wiring
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import IRunnerOfflineUnits
from winter_fleet.runner.transfer.ingest import IIngestStores
from winter_fleet.runner.transfer.moving import RunnerMove
from winter_fleet.runner.transfer.rows import (
    HostIngest,
    IReadCarriedHostRows,
    IRunnerRowRemoval,
    IRunnerTransfer,
    IWriteCarriedHosting,
    IWriteCarriedHubTokenRepository,
    IWriteHostIngestRepository,
)
from winter_fleet.runner.transfer.runner_stores import (
    HeldBinding,
    IRunnerStoreFile,
    IRunnerStoreFiles,
    RunnerStoreView,
)


@contextlib.contextmanager
def _engine(url: str) -> Generator[Engine]:
    engine = create_engine_from_url(url)
    try:
        yield engine
    finally:
        engine.dispose()


@dataclass(frozen=True)
class HostRecordFileReads:
    """What a store file holds of its host's records and settings that an offline verb reads."""

    workspaces: IReadHostRecordRepository
    subscriptions: IReadHostRecordRepository
    workspace_prompt: IReadWorkspacePromptRepository
    settings: IReadHostSettings
    pass_snapshot: IReadHostPassSnapshot


@dataclass
class OfflineStoreUnits:
    """A stopped host's store opened for units of work: the opener, and the connections a participant in one of its
    units resolves the token over."""

    units: IRunnerOfflineUnits
    connections: RunnerStoreConnections
    removal: IRunnerRowRemoval
    host_ingest: IWriteHostIngestRepository
    carried: IReadCarriedHostRows
    hosted: IWriteCarriedHosting
    hub_tokens: IWriteCarriedHubTokenRepository
    names: IReadRunnerNames


@dataclass
class RunnerCopyFiles:
    source: IRunnerStoreFile
    destination: IRunnerStoreFile
    transfer: IRunnerTransfer


@dataclass(frozen=True)
class RunnerStoreFiles:
    """The offline verbs' reach into store files by URL — each call opens its engines and disposes of them before it
    returns, so a verb holds no store open between its steps."""

    errors: RunnerStoreErrorFactory
    clock: IClock

    def reads_for(self, runner_id: str) -> RunnerBoundStoreFiles:
        return RunnerBoundStoreFiles(self, runner_id)

    def for_runner(self, runner_id: str) -> RunnerMove:
        return RunnerMove(self.reads_for(runner_id), runner_id)

    def named_runners(self, url: str) -> tuple[str, ...]:
        with _engine(url) as engine:
            return wiring.build_host_stores(engine, errors=self.errors, clock=self.clock).runner_audit.named_runners()

    def host_identity(self, url: str) -> HostIdentity | None:
        with _engine(url) as engine:
            host = wiring.build_host_stores(engine, errors=self.errors, clock=self.clock)
            return host.host_identity.host_identity()

    def sealed_key_ids(self, url: str) -> frozenset[str]:
        with _engine(url) as engine:
            return wiring.build_host_stores(engine, errors=self.errors, clock=self.clock).hub_tokens.key_ids()

    def held_bindings(self, url: str) -> tuple[HeldBinding, ...]:
        with _engine(url) as engine:
            named = wiring.build_host_stores(engine, errors=self.errors, clock=self.clock).runner_audit.named_runners()
            return tuple(
                HeldBinding(runner_id, binding)
                for runner_id in named
                for binding in wiring.runner_file_reads(
                    RunnerStoreConnections(engine, self.errors, runner_id)
                ).environments.held_bindings()
            )

    @contextlib.contextmanager
    def host_reads(self, url: str) -> Generator[HostRecordFileReads]:
        """The host record reads of the store at ``url``, over an engine disposed of when the block ends."""
        with _engine(url) as engine:
            host = wiring.build_host_stores(engine, errors=self.errors, clock=self.clock)
            yield HostRecordFileReads(
                workspaces=host.workspaces,
                subscriptions=host.subscriptions,
                workspace_prompt=host.workspace_prompt,
                settings=host.settings,
                pass_snapshot=host.pass_snapshot,
            )


@dataclass(frozen=True)
class RunnerBoundStoreFiles:
    """:class:`RunnerStoreFiles` bound to one runner."""

    files: RunnerStoreFiles
    runner_id: str

    @contextlib.contextmanager
    def open(self, url: str, runner_id: str) -> Generator[OfflineStoreUnits]:
        if runner_id != self.runner_id:
            raise ValueError("store file belongs to another runner")
        with _engine(url) as engine:
            connections = RunnerStoreConnections(engine, self.files.errors, runner_id)
            host = wiring.host_stores(connections, self.files.clock)
            yield OfflineStoreUnits(
                units=wiring.offline_units(connections, host),
                connections=connections,
                removal=wiring.runner_row_removal_store(connections),
                host_ingest=host.host_ingests,
                carried=host.host_ingests,
                hosted=host.hosted_runners,
                hub_tokens=host.hub_tokens,
                names=host.runner_audit,
            )

    @contextlib.contextmanager
    def open_copy(self, source_url: str, destination_url: str, runner_id: str) -> Generator[RunnerCopyFiles]:
        with self.open(source_url, runner_id) as source, self.open(destination_url, runner_id) as destination:
            yield RunnerCopyFiles(
                source, destination, wiring.runner_transfer_store(source.connections, destination.connections)
            )

    def runner_view(self, url: str) -> RunnerStoreView:
        errors, clock = self.files.errors, self.files.clock
        with _engine(url) as engine:
            runner = wiring.runner_file_reads(RunnerStoreConnections(engine, errors, self.runner_id))
            host = wiring.build_host_stores(engine, errors=errors, clock=clock)
            identity = runner.identity.runner_identity()
            return RunnerStoreView(
                named_runners=host.runner_audit.named_runners(),
                tenant_id=identity.tenant_id if identity is not None else None,
                open_elicitation_lease_ids=frozenset(runner.elicitations.in_flight_elicitation_lease_ids()),
                open_takeover_chunk_ids=frozenset(runner.takeover.open_takeover_chunk_ids()),
                held_bindings=tuple(runner.environments.held_bindings()),
                last_alive_at=host.daemon_liveness.last_daemon_liveness(),
                served_projects=_served_slugs(runner.served_projects.served_projects_answer()),
            )

    def latest_host_ingest(self, url: str) -> HostIngest | None:
        with _engine(url) as engine:
            host = wiring.build_host_stores(engine, errors=self.files.errors, clock=self.files.clock)
            return host.host_ingests.latest_host_ingest(self.runner_id)

    def sealed_hub_token(self, url: str) -> SealedHubToken | None:
        with _engine(url) as engine:
            host = wiring.build_host_stores(engine, errors=self.files.errors, clock=self.files.clock)
            return host.hub_tokens.sealed(self.runner_id)


def _served_slugs(answer: ServedProjectsAnswer | None) -> tuple[str, ...]:
    if answer is None:
        return ()
    return tuple(p.slug or p.entry for p in answer.projects if p.resolved())


_ingest_stores_conforms: type[IIngestStores] = RunnerStoreFiles
_runner_bound_stores_conforms: type[IRunnerStoreFiles] = RunnerBoundStoreFiles


def runner_store_files(clock: IClock) -> RunnerStoreFiles:
    """The store-file reach over the borrowed wall clock."""
    return RunnerStoreFiles(RunnerStoreErrorFactory(get_logger("winter_fleet.runner.store")), clock)
