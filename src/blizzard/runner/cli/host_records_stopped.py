"""The ``workspace`` / ``subscription`` record verbs on a stopped host: its records read and written through the host
command root over its store, each write under the store write guard."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any, cast

import click
from pydantic import BaseModel

from blizzard.cli.collaborators import CliCollaborators
from blizzard.foundation.host_record_kind import RecordKind
from blizzard.foundation.settings_record.refusals import SettingsInvalid, SettingsRevisionConflict
from blizzard.runner.api.host_records import subscription_list, workspace_view
from blizzard.runner.cli.daemon import Door
from blizzard.runner.cli.host_command_root import host_command_root
from blizzard.runner.cli.store_guard import store_write_guard
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_record_seed import HostRecordReads, HostRecordSeed
from blizzard.runner.host_records.model import HostRecord, RecordExists, RecordUnknown
from blizzard.runner.host_records.service import HostRecordService, HostRecordServices
from blizzard.runner.hosting.model import CLI, OPERATOR
from blizzard.runner.hosting.roster import IReadHostRoster
from blizzard.runner.usage.repository import IReadExternalUsageRepository

#: A write on one kind's record service: the record as written, and as it stood before (``None`` for a create).
type RecordAct = Callable[[HostRecordService], tuple[HostRecord, HostRecord | None]]


def views(
    ctx: click.Context, config: HostConfig, kind: RecordKind, *, retired: bool, key: str | None = None
) -> list[dict[str, Any]]:
    """The stopped host's records of ``kind`` — only ``key``'s when given, the retired ones only when ``retired`` —
    as its routes view them once its next start seeds its file's tables; a stopped host's runners spend nothing, so
    no subscription names a spender."""
    with host_command_root(
        config,
        clock=CliCollaborators.of(ctx).wall_clock,
        environ=os.environ,
        collaborators={"reads": HostRecordReads, "usage": IReadExternalUsageRepository},
    ) as opened:
        records = [
            record
            for record in cast(HostRecordReads, opened["reads"]).held(kind)
            if (key is None or record.key == key) and (retired or not record.retired)
        ]
        if kind is RecordKind.WORKSPACE:
            listed: list[BaseModel] = [workspace_view(record) for record in records]
        else:
            usage = cast(IReadExternalUsageRepository, opened["usage"])
            listed = list(subscription_list(records, usage, {}).items)
    return [view.model_dump(mode="json") for view in listed]


def write(
    ctx: click.Context, config: HostConfig, door: Door, kind: RecordKind, what: str, act: RecordAct
) -> tuple[HostRecord, HostRecord | None]:
    """``act`` on the stopped host's ``kind`` service, holding its directory, the file's records seeded first as its
    next start would."""
    with host_command_root(
        config,
        clock=CliCollaborators.of(ctx).wall_clock,
        environ=os.environ,
        collaborators={
            "roster": IReadHostRoster,
            "seed": HostRecordSeed,
            "reads": HostRecordReads,
            "services": HostRecordServices,
        },
    ) as opened:
        roster = cast(IReadHostRoster, opened["roster"])
        with store_write_guard(config, action=what, door=door, roster=roster, refuse_foreign=True):
            cast(HostRecordSeed, opened["seed"]).seed()
            try:
                cast(HostRecordReads, opened["reads"]).recorded_host_config()
            except ValueError as exc:
                raise click.ClickException(f"host: {exc}") from exc
            service = cast(HostRecordServices, opened["services"])[kind]
            try:
                return act(service)
            except (RecordUnknown, RecordExists, SettingsRevisionConflict) as exc:
                raise click.ClickException(f"did not {what}: {exc}") from exc
            except SettingsInvalid as exc:
                problems = "; ".join(f"{key}: {why}" for key, why in sorted(exc.errors.items()))
                raise click.ClickException(f"did not {what}: {problems}") from exc


def creating(key: str, sets: Mapping[str, object]) -> RecordAct:
    """Create record ``key`` stating ``sets``."""
    return lambda service: (service.create(key, sets, actor=OPERATOR, door=CLI), None)


def editing(key: str, sets: Mapping[str, object], cleared: frozenset[str]) -> RecordAct:
    """Set ``sets`` on record ``key`` and return each of ``cleared`` to its default, at the revision it is read at."""

    def act(service: HostRecordService) -> tuple[HostRecord, HostRecord | None]:
        held = service.held(key)
        return service.edit(held, sets, cleared, if_match=held.revision, actor=OPERATOR, door=CLI), held

    return act


def lifecycle(verb: str, key: str) -> RecordAct:
    """Retire record ``key``, or enable it, as ``verb`` says."""

    def act(service: HostRecordService) -> tuple[HostRecord, HostRecord | None]:
        held = service.held(key)
        op = service.retire if verb == "retire" else service.enable
        return op(held, actor=OPERATOR, door=CLI), held

    return act
