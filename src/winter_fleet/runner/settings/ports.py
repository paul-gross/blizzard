"""Runner-bound and host settings read and write seams."""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.settings_record.validator import Validate
from winter_fleet.foundation.settings_record.vocabulary import Change, Door, Entry, FieldChange, Op
from winter_fleet.runner.host_records.model import HostRecord, HostRecordsSnapshot
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction

if TYPE_CHECKING:
    from winter_fleet.runner.settings.apply import HostSettingsPlan


@domain_model
@dataclass(frozen=True)
class SettingsSnapshot:
    """One coherent revision and its entries."""

    revision: int
    entries: Mapping[str, Entry]

    def version(self) -> Hashable:
        """What moves whenever anything this snapshot resolves from moves: its revision."""
        return self.revision


@domain_model
@dataclass(frozen=True)
class SettingsPair:
    """The host record and one runner's, as they stood together at one moment; ``host`` is ``None`` for a runner
    resolved without the host's record."""

    host: SettingsSnapshot | None
    runner: SettingsSnapshot

    def host_revision(self) -> int | None:
        return self.host.revision if self.host is not None else None

    def host_version(self) -> Hashable:
        """What moves whenever anything the host's side of the pair resolves from moves."""
        return self.host.version() if self.host is not None else None


@domain_model
@dataclass(frozen=True)
class SettingsChange:
    id: int
    recorded_at: datetime
    revision: int
    op: str
    door: str
    actor: str
    apply_id: str | None
    diff: tuple[FieldChange, ...]


@domain_model
@dataclass(frozen=True)
class HostSettingsChange(SettingsChange):
    """A host change row: which of the host's records it moved, and which one within that kind."""

    record_kind: str
    record_key: str | None


class ISettingsRows[C](Protocol):
    """One settings record's rows, read and written on the locked transaction ``conn`` each call is handed."""

    def revision(self, conn: C) -> int: ...

    def entries(self, conn: C) -> Mapping[str, Entry]: ...

    def bump_revision(self, conn: C) -> int: ...

    def write_entries(self, conn: C, moved: Mapping[str, Entry], *, revision: int) -> None: ...


class IAppendSettingsChange[C](Protocol):
    """Appends the change row of one record's write."""

    def __call__(
        self,
        conn: C,
        *,
        diff: Sequence[FieldChange],
        op: Op,
        door: Door,
        actor: str,
        apply_id: str | None,
        revision: int,
    ) -> None: ...


class IReadRunnerSettings(Protocol):
    def snapshot(self, *, transaction: RunnerReadTransaction | None = None) -> SettingsSnapshot:
        """The record as ``transaction`` reads it, else as one fresh read does."""
        ...

    def snapshot_with_provenance(self) -> tuple[SettingsSnapshot, Mapping[str, SettingsChange]]: ...

    def changes(self, *, limit: int, before: int | None = None) -> tuple[SettingsChange, ...]: ...

    def provenance(self) -> Mapping[str, SettingsChange]: ...


class IWriteRunnerSettings(IReadRunnerSettings, Protocol):
    def seed(
        self,
        file: ConfigView,
        keys: Sequence[str],
        *,
        validate: Validate,
        aliases: Mapping[str, str] | None = None,
        transaction: LockedRunnerTransaction,
    ) -> None:
        """Seed on ``transaction``, which locks the bound runner's key; refused for a runner with no identity."""
        ...

    def write(
        self,
        change: Change,
        *,
        if_match: int | None,
        validate: Validate,
        door: Door,
        actor: str,
        apply_id: str | None = None,
        transaction: LockedRunnerTransaction,
    ) -> tuple[FieldChange, ...]:
        """Write on ``transaction``, which locks the bound runner's key; refused for a runner with no identity."""
        ...


class IHeldSettingsRecords(Protocol):
    """The settings record of each runner the host serves now, by id, as a host settings document's apply reaches
    them."""

    def records(self) -> Mapping[str, IWriteRunnerSettings]: ...


class IReadHostSettings(Protocol):
    def snapshot(self, *, transaction: RunnerReadTransaction | None = None) -> SettingsSnapshot:
        """The record as ``transaction`` reads it, else as one fresh read does."""
        ...

    def revision(self) -> int: ...

    def snapshot_with_provenance(self) -> tuple[SettingsSnapshot, Mapping[str, HostSettingsChange]]: ...

    def changes(
        self,
        *,
        limit: int,
        before: int | None = None,
        record_kind: str | None = None,
        record_key: str | None = None,
    ) -> tuple[HostSettingsChange, ...]: ...


class IWriteHostSettings(IReadHostSettings, Protocol):
    def seed(
        self,
        source: ConfigView,
        keys: Sequence[str],
        *,
        validate: Validate,
        transaction: LockedRunnerTransaction,
    ) -> None:
        """Seed on ``transaction``, which locks the host settings key."""
        ...

    def write(
        self,
        change: Change,
        *,
        if_match: int | None,
        validate: Validate,
        door: Door,
        actor: str,
        apply_id: str | None = None,
        transaction: LockedRunnerTransaction,
    ) -> tuple[FieldChange, ...]:
        """Write on ``transaction``, which locks the host settings key."""
        ...


class IReadHostPassSnapshot(Protocol):
    """What a host pass resolves from, each read one committed state of the store."""

    def snapshot(self) -> tuple[SettingsSnapshot, HostRecordsSnapshot]:
        """The host's own record beside its workspace and subscription records, read together."""
        ...

    def records(self) -> HostRecordsSnapshot:
        """The workspace and subscription records alone, both kinds read together."""
        ...


class IWakeDrivers(Protocol):
    """The host's timed drivers, woken to re-read their intervals."""

    def wake(self) -> None: ...


@domain_model
@dataclass(frozen=True)
class PreparedApply:
    """A planned document apply, its workspace and subscription writes already judged, and how each settings write
    it makes judges its candidate: the host record's, and each stated runner's by id."""

    plan: HostSettingsPlan
    validate_host: Validate
    validate_runner: Mapping[str, Validate]


class IJudgeHostApply(Protocol):
    """How a document apply's writes are judged: each beside the host entries and records the whole apply leaves, as
    the host file would be at boot."""

    def host(self, entries: Mapping[str, Entry], records: HostRecordsSnapshot) -> Mapping[str, str]: ...

    def record(
        self, kind: RecordKind, candidate: HostRecord, entries: Mapping[str, Entry], records: HostRecordsSnapshot
    ) -> Mapping[str, str]: ...

    def runner(
        self,
        runner_id: str,
        entries: Mapping[str, Entry],
        *,
        host_entries: Mapping[str, Entry],
        records: HostRecordsSnapshot,
    ) -> Mapping[str, str] | None:
        """``None`` when the host no longer serves ``runner_id``, so there is nothing to judge it against."""
        ...
