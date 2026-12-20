"""The host-record repository and validation seams."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.runner.host_records.model import HostRecord, RecordActor, RecordWrite
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction


class IReadHostRecordRepository(Protocol):
    """One kind's records: each keyed by its immutable key, its state derived from its newest lifecycle fact."""

    def record(self, key: str) -> HostRecord | None:
        """The record ``key``, retired or not; ``None`` when the host never held one."""
        ...

    def records(
        self, *, retired: bool = False, transaction: RunnerReadTransaction | None = None
    ) -> tuple[HostRecord, ...]:
        """The active records in key order, read at once — on ``transaction`` when given; the retired ones beside them
        when ``retired``."""
        ...


class IWriteHostRecordRepository(IReadHostRecordRepository, Protocol):
    def apply(self, write: RecordWrite, by: RecordActor, *, transaction: LockedRunnerTransaction) -> None:
        """Write ``write`` on ``transaction``, which locks the kind's key: the record row at its new revision, its
        lifecycle fact if any, and its ``host_setting_changes`` row. Refused with
        :class:`~winter_fleet.foundation.settings_record.refusals.SettingsRevisionConflict` when the stored revision is
        no longer the one ``write`` was decided against, and
        :class:`~winter_fleet.runner.host_records.model.RecordExists` when a create's key is held."""
        ...


class IReadHostWorkspaceRecords(IReadHostRecordRepository, Protocol):
    """The host's workspace record reads."""


class IWriteHostWorkspaceRecords(IWriteHostRecordRepository, IReadHostWorkspaceRecords, Protocol):
    """The host's workspace record writes."""


class IReadHostSubscriptionRecords(IReadHostRecordRepository, Protocol):
    """The host's subscription record reads."""


class IWriteHostSubscriptionRecords(IWriteHostRecordRepository, IReadHostSubscriptionRecords, Protocol):
    """The host's subscription record writes."""


class IHostRecordValidator(Protocol):
    """A candidate record judged as the host file's table would be at boot, beside the host's other active
    records."""

    def problems(self, kind: RecordKind, candidate: HostRecord) -> Mapping[str, str]:
        """Each failing setting of ``candidate`` and why; empty when the host file would load with it."""
        ...
