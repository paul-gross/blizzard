"""The host-records area's seed of its file's tables, and the reads of its records as they stand once seeded: each
``[[workspace]]`` and ``[[subscription]]`` table becomes the record a seed makes of it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import cast

from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.runner.harness.workspace_prompts import IReadWorkspacePromptRepository
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_records.model import HostRecord, HostRecordsSnapshot, key_name
from winter_fleet.runner.host_records.ports import IReadHostSubscriptionRecords, IReadHostWorkspaceRecords
from winter_fleet.runner.host_records.prompt import PromptChange
from winter_fleet.runner.host_records.service import HostRecordServices
from winter_fleet.runner.host_settings_reader import HostSettingsReader, HostSettingsSnapshot


@dataclass(frozen=True)
class HostRecordReads:
    """The host's records read with no write, as they stand once ``config``'s tables are seeded."""

    config: HostConfig
    workspaces: IReadHostWorkspaceRecords
    subscriptions: IReadHostSubscriptionRecords
    prompts: IReadWorkspacePromptRepository
    reader: HostSettingsReader

    def file_records(self) -> tuple[HostRecord, ...]:
        """Each ``[[workspace]]`` and ``[[subscription]]`` table as the record a seed makes of it, whole from its
        table, the first of a key only. A deprecated ``workspace_prompt`` override for a workspace is its ``prompt``,
        with ``prompt_file`` and ``prompt_package`` at their defaults, since the override already won over every file
        prompt."""
        authored = self.config.authored
        if authored is None:
            return ()
        records: dict[tuple[RecordKind, str], HostRecord] = {}
        for kind in (RecordKind.WORKSPACE, RecordKind.SUBSCRIPTION):
            tables = cast(object, authored.get(str(kind), []))
            for table in cast(list[object], tables) if isinstance(tables, list) else []:
                if not isinstance(table, dict):
                    continue
                entry = cast(dict[str, object], table)
                if not isinstance(key := entry.get(key_name(kind)), str) or (kind, key.strip()) in records:
                    continue
                settings = {name: value for name, value in entry.items() if name != key_name(kind)}
                if kind is RecordKind.WORKSPACE:
                    override = self.prompts.workspace_prompt_override(key.strip())
                    if override is not None:
                        settings = PromptChange.stating("prompt", override).applied_to(settings)
                records[kind, key.strip()] = HostRecord(kind, key.strip(), 0, settings)
        return tuple(records.values())

    def seeded(self) -> HostRecordsSnapshot:
        """The host's records as they stand once its file's tables are seeded (:meth:`HostRecordSeed.seed`), read
        with no write: for a verb that judges against them and must leave the store as it found it when it refuses."""
        workspaces = self.workspaces.records(retired=True)
        subscriptions = self.subscriptions.records()
        held = {(record.kind, record.key) for record in workspaces} | {
            (RecordKind.SUBSCRIPTION, record.key) for record in self.subscriptions.records(retired=True)
        }
        unseeded = [record for record in self.file_records() if (record.kind, record.key) not in held]

        def ordered(records: Sequence[HostRecord]) -> tuple[HostRecord, ...]:
            return tuple(sorted(records, key=lambda record: record.key))

        return HostRecordsSnapshot(
            workspaces=ordered(
                [r for r in workspaces if not r.retired] + [r for r in unseeded if r.kind is RecordKind.WORKSPACE]
            ),
            subscriptions=ordered([*subscriptions, *(r for r in unseeded if r.kind is RecordKind.SUBSCRIPTION)]),
            retired_workspaces=tuple(r for r in workspaces if r.retired),
        )

    def held(self, kind: RecordKind) -> tuple[HostRecord, ...]:
        """Every record of ``kind`` the host holds, retired ones included, once its file's tables are seeded — each
        one the store holds none of at the revision its seed writes — read with no write, so a stopped host's reads
        show what its next start serves."""
        repository = self.workspaces if kind is RecordKind.WORKSPACE else self.subscriptions
        held = repository.records(retired=True)
        keys = {record.key for record in held}
        unseeded = [
            replace(record, revision=1)
            for record in self.file_records()
            if record.kind is kind and record.key not in keys
        ]
        return tuple(sorted((*held, *unseeded), key=lambda record: record.key))

    def recorded_host_config(self, records: HostRecordsSnapshot | None = None) -> HostConfig:
        """``config`` with its workspaces and subscriptions the store's active records — or ``records`` — over its
        stored entries; raises :class:`ValueError` when they do not resolve."""
        if records is None:
            return self.reader.current()
        held = self.reader.store.snapshot()
        return self.reader.resolve(HostSettingsSnapshot(held.revision, held.entries, records))


@dataclass(frozen=True)
class HostRecordSeed:
    """The seed of the host file's tables into the records the store holds."""

    reads: HostRecordReads
    services: HostRecordServices

    def seed(self) -> None:
        """Each ``[[workspace]]`` and ``[[subscription]]`` table with no record becomes one
        (:meth:`HostRecordReads.file_records`), each its own write under the seed's door and actor; a record the
        store holds, retired or not, is never touched."""
        for record in self.reads.file_records():
            self.services[record.kind].seed(record.key, record.settings)
