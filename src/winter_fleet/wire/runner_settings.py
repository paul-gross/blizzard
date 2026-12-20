"""The runner's settings wire bodies: the settings view, the two change histories, and the host document and the
outcome of applying it."""

from __future__ import annotations

from typing import Annotated, Final

from pydantic import Field

from winter_fleet.foundation.config_apply_op import ConfigApplyOp
from winter_fleet.foundation.config_keys import Lifetime
from winter_fleet.foundation.host_record_kind import HostApplyKind, HostChangeKind
from winter_fleet.foundation.runner_setting_source import RunnerSettingSource
from winter_fleet.foundation.settings_record.vocabulary import Door, Op
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class SettingRow(WireModel):
    key: str
    value: object
    source: Annotated[RunnerSettingSource | Unrecognized, OPEN]
    lifetime: Annotated[Lifetime | Unrecognized, OPEN]
    revision: int | None = None
    written_at: str | None = None
    written_by: str | None = None


class FailureView(WireModel):
    revision: int
    error: str
    since: str


class InForce(WireModel):
    revision: int | None = None
    since: str | None = None
    failed: FailureView | None = None


class SettingsView(WireModel):
    revision: int
    in_force: InForce
    settings: list[SettingRow]
    settings_error: str | None = None


class EntryView(WireModel):
    value: object
    at_default: bool


class FieldChangeView(WireModel):
    key: str
    old: EntryView | None
    new: EntryView


class ChangeView(WireModel):
    id: int
    recorded_at: str
    revision: int
    op: Annotated[Op | Unrecognized, OPEN]
    door: Annotated[Door | Unrecognized, OPEN]
    actor: str
    apply_id: str | None
    diff: list[FieldChangeView]


class ChangesPage(WireModel):
    changes: list[ChangeView]
    next_before: int | None


class HostChangeView(ChangeView):
    """A host change row: the runner's, naming which of the host's records it moved."""

    #: Which kind of host record the row moved — ``host`` for the host's own entries; open, as later records add kinds.
    record_kind: Annotated[HostChangeKind | Unrecognized, OPEN]
    #: Which record of that kind; ``None`` for the host's own entries.
    record_key: str | None


class HostChangesPage(WireModel):
    changes: list[HostChangeView]
    next_before: int | None


#: A host settings document is the host file's shape: its host keys, and its ``[[runner]]``, ``[[workspace]]`` and
#: ``[[subscription]]`` tables.
HostSettingsDocument = dict[str, object]


class AppliedFieldChange(WireModel):
    """One key an apply moves, each side its stated value — ``null`` for absent or at its default. Shaped as the
    hub's apply diff."""

    field: str
    old: object = None
    new: object = None


class HostSettingsOutcome(WireModel):
    """One entry's outcome: ``kind`` the sort of record; ``key`` the host key, runner id, workspace id or
    subscription slug; ``op`` ``create``, ``edit`` or ``enable`` for a change written and ``unchanged`` for one that
    needed none."""

    kind: Annotated[HostApplyKind | Unrecognized, OPEN]
    key: str
    op: Annotated[ConfigApplyOp | Unrecognized, OPEN]
    diff: list[AppliedFieldChange] = Field(default_factory=list[AppliedFieldChange])


class HostSettingsApplyResponse(WireModel):
    """What an apply did, or — under ``dry_run`` — would do, with the identical ``outcomes``. ``apply_id`` groups the
    change rows a real apply wrote; ``null`` for a dry run, or for a document that writes nothing."""

    dry_run: bool
    apply_id: str | None = None
    outcomes: list[HostSettingsOutcome]


SUBSCRIPTION_UNKNOWN: Final = "urn:blizzard:problem:subscription-unknown"


RUNNER_SETTINGS_PROBLEM_TYPES: frozenset[str] = frozenset({SUBSCRIPTION_UNKNOWN})
