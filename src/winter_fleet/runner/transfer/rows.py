"""Moving one runner's rows between two runner stores — the seams ``runner ingest`` and ``runner store reset --runner``
stand on, in opposite directions.

A copy writes one runner's rows into a destination store in one transaction, issuing every surrogate key anew, merging
host rows by each table's declared treatment and sealing the hub token under the destination's key; it never writes
the source. A removal deletes one runner's rows from one store."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.runner.hosting.model import HostingFact
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction, RunnerTransaction

__all__ = [
    "CarriedHostRows",
    "DanglingReference",
    "HostIngest",
    "IReadCarriedHostRows",
    "IReadHostIngestRepository",
    "IRunnerRowRemoval",
    "IRunnerTransfer",
    "IWriteCarriedHosting",
    "IWriteCarriedHubTokenRepository",
    "IWriteHostIngestRepository",
    "IWriteRemovedHostingRepository",
    "IWriteRemovedHubTokenRepository",
    "RowCopy",
    "RunnerArrival",
    "WorkspacePromptConflict",
]


@domain_model
@dataclass(frozen=True)
class HostIngest:
    """One runner this host took in: from which resolved ``source``, the source's last liveness stamp at the copy
    (``None`` for a source that never ticked), and when, by this host's clock."""

    runner_id: str
    source: str
    source_alive_at: datetime | None
    ingested_at: datetime


@domain_model
@dataclass(frozen=True)
class RunnerArrival:
    """What a destination records of a runner it takes in, beside its rows: the ``ingest``, the ``hosting`` of its
    ``added`` fact, and its ``hub_token`` sealed there, if it brings one."""

    ingest: HostIngest
    hosting: HostingFact
    hub_token: SealedValue | None


class WorkspacePromptConflict(RuntimeError):
    """Both stores hold a different prompt override for one workspace: neither may silently win."""

    def __init__(self, workspace_id: str, held: str, offered: str) -> None:
        super().__init__(
            f"workspace {workspace_id} already has a prompt override here ({held!r}) and the source holds a "
            f"different one ({offered!r}); clear one of them first"
        )
        self.workspace_id = workspace_id
        self.held = held
        self.offered = offered


class DanglingReference(RuntimeError):
    """A required reference names a row the source does not hold, so no key in the destination can stand for it."""

    def __init__(self, column: str, value: int) -> None:
        super().__init__(f"{column} = {value} names a row the source does not hold")
        self.column = column
        self.value = value


@domain_model
@dataclass(frozen=True)
class RowCopy:
    """One copy's surrogate keys: table -> source key -> destination key. Filled by the bulk copy and by
    merge_host_rows's appended rows, read by remapped(); copy state, never a transaction."""

    runner_id: str
    issued: dict[str, dict[int, int]]


class IRunnerTransfer(Protocol):
    def copy_runner_tables(
        self,
        *,
        workspace_ids: Mapping[str, str],
        bound_workspaces: Sequence[str],
        source: RunnerReadTransaction,
        transaction: RunnerTransaction,
    ) -> tuple[RowCopy, dict[str, str]]:
        """Copy the bound runner's rows of every runner-scoped table by reflection, in reference order, and carry its
        outbox rows; return the issued keys and the workspace map, seeded from bound_workspaces so a bound
        workspace with no runner rows still carries its host rows. Resolves source against its source store and
        transaction against its destination store."""
        ...


class IRunnerRowRemoval(Protocol):
    def remove_runner_rows(self, *, keep_counters: bool, transaction: RunnerTransaction) -> None:
        """Delete the bound runner's rows from every runner-scoped table the store holds."""
        ...


class IReadCarriedHostRows(Protocol):
    def carried_host_rows(self, *, transaction: RunnerReadTransaction) -> CarriedHostRows:
        """Every host-scoped row the copy carries, in reference order, grouped by table."""
        ...


@domain_model
@dataclass(frozen=True)
class CarriedHostRows:
    """Opaque to the domain: built by carried_host_rows, consumed by merge_host_rows, as RowCopy is."""

    tables: Mapping[str, list[dict[str, Any]]]


class IReadHostIngestRepository(Protocol):
    """Read the ingests this host has recorded."""

    def latest_host_ingest(self, runner_id: str) -> HostIngest | None:
        """The newest ingest recorded for ``runner_id``, or ``None`` if this host never ingested it."""
        ...


class IWriteHostIngestRepository(IReadHostIngestRepository, Protocol):
    """The host half of a copy: its host-row merge and its ingest record, each on the copy's own transaction."""

    def merge_host_rows(
        self, copy: RowCopy, rows: CarriedHostRows, *, workspaces: Mapping[str, str], transaction: RunnerTransaction
    ) -> None: ...
    def record_host_ingest(self, ingest: HostIngest, *, transaction: RunnerTransaction) -> None: ...


class IWriteRemovedHostingRepository(Protocol):
    def drop(self, runner_id: str, *, transaction: RunnerTransaction) -> bool: ...


class IWriteRemovedHubTokenRepository(Protocol):
    def drop(self, runner_id: str, *, transaction: RunnerTransaction | None = None) -> bool: ...


class IWriteCarriedHosting(IWriteRemovedHostingRepository, Protocol):
    def host(
        self,
        runner_ids: Sequence[str],
        hosting: HostingFact,
        *,
        alongside: Sequence[str],
        transaction: LockedRunnerTransaction,
    ) -> tuple[str, ...]: ...


class IWriteCarriedHubTokenRepository(IWriteRemovedHubTokenRepository, Protocol):
    def seal_if_absent(
        self, runner_id: str, sealed: SealedValue, *, at: datetime, transaction: LockedRunnerTransaction | None = None
    ) -> bool: ...
