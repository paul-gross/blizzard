"""Human access to the host's own store-backed settings record."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter

from winter_fleet.foundation.host_record_kind import HostChangeKind
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid, SettingsRevisionConflict
from winter_fleet.foundation.settings_record.vocabulary import Door, Entry, Op
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.runner.api.federation import require_superuser
from winter_fleet.runner.api.problems import reject_worker_credential
from winter_fleet.runner.api.settings import (
    SETTINGS_PROBLEM,
    WRITE_RESPONSES,
    SettingsWrite,
    entry_view,
    settings_problem,
)
from winter_fleet.runner.api.wiring import not_wired
from winter_fleet.runner.auth.session import RunnerSession
from winter_fleet.runner.host_settings_reader import HostSettingsInForce
from winter_fleet.runner.settings.apply import ApplyInvalid, ApplyRefusal, DocumentOutcome
from winter_fleet.runner.settings.authoring import HostSettingsApplication, HostSettingsAuthoring
from winter_fleet.runner.settings.policy import SettingRefusal
from winter_fleet.runner.settings.ports import HostSettingsChange, SettingsSnapshot
from winter_fleet.wire.runner_settings import (
    AppliedFieldChange,
    EntryView,
    FailureView,
    FieldChangeView,
    HostChangesPage,
    HostChangeView,
    HostSettingsApplyResponse,
    HostSettingsDocument,
    HostSettingsOutcome,
    InForce,
    SettingRow,
    SettingsView,
)
from winter_fleet.wire.vocabulary import OPEN, open_value

router = APIRouter(
    prefix="/api/host/settings", tags=["host settings"], dependencies=[Depends(reject_worker_credential)]
)


def _held(held: HostSettingsInForce | None) -> HostSettingsInForce:
    if held is None:
        raise not_wired("host settings")
    return held


def _application(application: HostSettingsApplication | None) -> HostSettingsApplication:
    if application is None:
        raise not_wired("host settings apply")
    return application


def _view(held: HostSettingsInForce) -> SettingsView:
    reader = held.reader
    snapshot: SettingsSnapshot
    provenance: Mapping[str, HostSettingsChange]
    (snapshot, provenance), in_force_revision, in_force_since, failure = held.status(reader.snapshot_with_provenance)
    in_force = InForce(
        revision=in_force_revision,
        since=in_force_since,
        failed=FailureView(revision=failure[0], error=failure[1], since=failure[2]) if failure else None,
    )
    try:
        values = reader.resolve(snapshot).settings_values()
    except ValueError as exc:
        return SettingsView(revision=snapshot.revision, in_force=in_force, settings=[], settings_error=str(exc))
    rows: list[SettingRow] = []
    for key, selection in reader.effective(snapshot).items():
        change = provenance.get(key)
        if selection.value_from == "entry":
            assert selection.entry is not None
            value = selection.entry.value
        else:
            value = values[key]
        rows.append(
            SettingRow(
                key=key,
                value=value,
                source=selection.source,
                lifetime=selection.lifetime,
                revision=change.revision if change else None,
                written_at=iso_utc(change.recorded_at) if change else None,
                written_by=change.actor if change else None,
            )
        )
    return SettingsView(revision=snapshot.revision, in_force=in_force, settings=rows)


@router.get("", response_model=SettingsView)
@inject_sync
def get_host_settings(held: FromDishka[HostSettingsInForce | None]) -> SettingsView:
    return _view(_held(held))


@router.patch("", response_model=SettingsView, responses=WRITE_RESPONSES)
@inject_sync
def patch_host_settings(
    body: SettingsWrite,
    session: Annotated[RunnerSession, Depends(require_superuser)],
    authoring: FromDishka[HostSettingsAuthoring | None],
    held: FromDishka[HostSettingsInForce | None],
    if_match: Annotated[str | None, Header()] = None,
) -> SettingsView | JSONResponse:
    try:
        revision = int(if_match) if if_match is not None else None
    except ValueError:
        revision = None
    if authoring is None:
        raise not_wired("host settings authoring")
    try:
        authoring.edit(body.set, frozenset(body.unset), if_match=revision, door="api", actor=session.username)
    except SettingRefusal as exc:
        return settings_problem(422, exc.code, str(exc), key=exc.key)
    except SettingsRevisionConflict as exc:
        return settings_problem(409, "revision_conflict", str(exc), current=exc.current)
    except SettingsInvalid as exc:
        return settings_problem(
            422,
            "settings_invalid",
            str(exc),
            errors=[{"key": key, "message": message} for key, message in exc.errors.items()],
        )
    return _view(_held(held))


#: Parses a stored ``record_kind``.
_CHANGE_KIND: TypeAdapter[HostChangeKind | Unrecognized] = TypeAdapter(Annotated[HostChangeKind | Unrecognized, OPEN])


@router.get("/changes", response_model=HostChangesPage)
@inject_sync
def host_settings_changes(
    held: FromDishka[HostSettingsInForce | None],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: Annotated[int | None, Query(ge=1)] = None,
    record_kind: str | None = None,
    record_key: str | None = None,
) -> HostChangesPage:
    reader = _held(held).reader
    changes = reader.changes(limit=limit + 1, before=before, record_kind=record_kind, record_key=record_key)
    page = changes[:limit]
    return HostChangesPage(
        changes=[
            HostChangeView(
                id=c.id,
                recorded_at=iso_utc(c.recorded_at),
                revision=c.revision,
                op=open_value(Op, c.op),
                door=open_value(Door, c.door),
                actor=c.actor,
                apply_id=c.apply_id,
                diff=[
                    FieldChangeView(
                        key=d.key, old=entry_view(d.old), new=EntryView(value=d.new.value, at_default=d.new.at_default)
                    )
                    for d in c.diff
                ],
                record_kind=_CHANGE_KIND.validate_python(c.record_kind),
                record_key=c.record_key,
            )
            for c in page
        ],
        next_before=page[-1].id if len(changes) > limit else None,
    )


#: A document apply's refusals: a superuser is required, and any refused entry fails the whole document.
APPLY_RESPONSES: dict[int | str, dict[str, object]] = {
    403: {"description": "Superuser required"},
    422: {
        "description": "A refused, malformed or invalid document entry; nothing is written",
        "content": {"application/problem+json": SETTINGS_PROBLEM},
    },
}


def _applied_value(entry: Entry | None) -> object:
    return None if entry is None or entry.at_default else entry.value


def _outcome(outcome: DocumentOutcome) -> HostSettingsOutcome:
    return HostSettingsOutcome(
        kind=outcome.kind,
        key=outcome.key,
        op=outcome.op,
        diff=[
            AppliedFieldChange(field=change.key, old=_applied_value(change.old), new=_applied_value(change.new))
            for change in outcome.diff
        ],
    )


@router.post("/apply", response_model=HostSettingsApplyResponse, responses=APPLY_RESPONSES)
@inject_sync
def apply_host_settings(
    document: HostSettingsDocument,
    session: Annotated[RunnerSession, Depends(require_superuser)],
    application: FromDishka[HostSettingsApplication | None],
    dry_run: bool = False,
) -> HostSettingsApplyResponse | JSONResponse:
    """Apply a host settings document whole: every entry it states is reconciled in one transaction, and a record it
    omits is left as it stands. ``dry_run`` makes and rolls back the same writes."""
    application = _application(application)
    try:
        apply_id, plan = application.apply(document, actor=session.username, dry_run=dry_run)
    except ApplyRefusal as exc:
        return settings_problem(
            422, exc.code, str(exc), key=exc.key, record_kind=exc.record_kind, record_key=exc.record_key
        )
    except ApplyInvalid as exc:
        return settings_problem(
            422,
            "settings_invalid",
            str(exc),
            errors=[{"key": key, "message": message} for key, message in exc.errors.items()],
            record_kind=exc.record_kind,
            record_key=exc.record_key,
        )
    return HostSettingsApplyResponse(dry_run=dry_run, apply_id=apply_id, outcomes=[_outcome(o) for o in plan.outcomes])


@router.get("/export", response_model=HostSettingsDocument)
@inject_sync
def export_host_settings(application: FromDishka[HostSettingsApplication | None]) -> HostSettingsDocument:
    """The host settings document stating every entry not at its default; applied back, it moves nothing."""
    return _application(application).export()
