"""Moving one runner's rows between two runner stores — the seams ``runner ingest`` and ``runner store reset --runner``
stand on, in opposite directions.

A copy writes one runner's rows into a destination store in one transaction, issuing every surrogate key anew, merging
host rows by each table's declared treatment and sealing the hub token under the destination's key; it never writes
the source. A removal deletes one runner's rows from one store."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from blizzard.foundation.roles import domain_model
from blizzard.foundation.secrets.sealing import SealedValue
from blizzard.runner.hosting.model import HostingFact

__all__ = [
    "DanglingReference",
    "HostIngest",
    "IReadHostIngestRepository",
    "IRunnerRemovalHandle",
    "IRunnerRowRemoval",
    "IRunnerTransfer",
    "IRunnerTransferHandle",
    "IWriteCarriedHosting",
    "IWriteCarriedHubTokenRepository",
    "IWriteHostIngestRepository",
    "IWriteRemovedHostingRepository",
    "IWriteRemovedHubTokenRepository",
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


class IRunnerTransferHandle(Protocol):
    """One open copy — a read of the source and a write transaction on the destination. The domain-facing view
    declares no connection access; each store's own ``*_locked`` method recovers what it runs on."""

    @property
    def runner_id(self) -> str:
        """The runner the copy moves."""
        ...


class IRunnerRemovalHandle(Protocol):
    """One open removal — the source's write transaction. Like the copy's handle it declares no connection access."""

    @property
    def runner_id(self) -> str:
        """The runner the removal deletes."""
        ...


class IReadHostIngestRepository(Protocol):
    """Read the ingests this host has recorded."""

    def latest_host_ingest(self, runner_id: str) -> HostIngest | None:
        """The newest ingest recorded for ``runner_id``, or ``None`` if this host never ingested it."""
        ...


class IWriteHostIngestRepository(IReadHostIngestRepository, Protocol):
    """The host half of a copy: its host-row merge and its ingest record, each on the copy's own transaction."""

    def merge_host_rows_locked(self, handle: IRunnerTransferHandle, *, workspaces: Mapping[str, str]) -> None:
        """Apply each host-scoped table's declared treatment to the source's host rows on ``handle``'s transaction.
        ``workspaces`` maps each workspace id the moving runner's rows name to the id it takes in the destination.
        Raises :class:`WorkspacePromptConflict` when both stores override one workspace's prompt differently."""
        ...

    def record_host_ingest_locked(self, handle: IRunnerTransferHandle, ingest: HostIngest) -> None:
        """Append ``ingest`` on ``handle``'s transaction."""
        ...


class IWriteCarriedHosting(Protocol):
    """The destination's hosting of the moving runner a copy records, on the copy's own transaction."""

    def host_carried_locked(
        self, handle: IRunnerTransferHandle, hosting: HostingFact, *, alongside: Sequence[str]
    ) -> bool:
        """Host the moving runner on ``handle``'s transaction, its ``added`` fact as ``hosting`` states it, unless the
        destination already holds it; whether it was hosted. A destination hosting no runner yet first hosts every
        runner ``alongside`` (the ones its identity rows already name) under the seed's door and actor, so no identity
        row is left unhosted."""
        ...


class IWriteCarriedHubTokenRepository(Protocol):
    """The destination's sealed hub token a copy carries, on the copy's own transaction."""

    def seal_carried_locked(self, handle: IRunnerTransferHandle, sealed: SealedValue, *, at: datetime) -> bool:
        """Insert ``sealed`` as the moving runner's first row on ``handle``'s transaction unless the destination
        holds one; whether it was inserted."""
        ...


class IWriteRemovedHubTokenRepository(Protocol):
    """The source's sealed hub token of the leaving runner, deleted on the removal's own transaction."""

    def drop_removed_locked(self, handle: IRunnerRemovalHandle) -> bool:
        """Delete the leaving runner's hub token row on ``handle``'s transaction; whether one was deleted. A store
        without the table has none."""
        ...


class IWriteRemovedHostingRepository(Protocol):
    """The source's hosting of the leaving runner, deleted on the removal's own transaction."""

    def drop_removed_locked(self, handle: IRunnerRemovalHandle) -> bool:
        """Delete the leaving runner's hosted facts and hosted row on ``handle``'s transaction; whether a hosted row
        was deleted. A store without the table hosts none."""
        ...


class IRunnerTransfer(Protocol):
    """Copy one runner from a source store into a destination store."""

    def copy_runner(
        self,
        *,
        workspace_ids: Mapping[str, str] | None = None,
        bound_workspaces: Sequence[str] = (),
        arrival: RunnerArrival | None = None,
    ) -> None:
        """Copy every runner-scoped row of the runner, its outbox rows under their own ``seq``s and each lane's counter
        at the larger of the two stores', then merge the source's host rows and, given an ``arrival``, record its
        ingest, host the runner and seal its token — all in one destination transaction, so a failure leaves the
        destination as it was. ``workspace_ids`` renames a workspace id the copied rows name; an id it leaves out keeps
        its name. The workspaces the host merge carries are the ``bound_workspaces`` the runner's ``[[runner]]`` binds,
        each under its renamed id, and then the ones its rows name: a runner bound to a workspace that no row of it
        names still carries that workspace's host-scoped rows."""
        ...


class IRunnerRowRemoval(Protocol):
    """Delete one runner's rows from one store."""

    def remove_runner_rows(self, *, keep_counters: bool, drop_host: bool = False) -> None:
        """Delete every runner-scoped row of the runner, its identity included, in one transaction; other host rows
        stay. ``keep_counters`` leaves its outbox counters, so a runner that runs here again never issues a ``seq`` at
        or below one its hub already holds. ``drop_host`` deletes, in that same transaction, the runner's sealed hub
        token and its hosting, since it has left the host."""
        ...
