"""Urgency routes — create, list, show, edit, retire, enable, the icon, and the set's two reorders.

The controller stays read-only (``bzh:controller-read-only``), resolving ``{key}`` and every urgency a body names — an
id or a slug — before delegating to the domain (``bzh:domain-takes-objects``). Every write needs ``config:edit`` and
carries the request's :class:`ChangeContext`; a retire tells the domain whether the caller holds ``chunk:control``,
which a retire moving open work needs beside it. What a write moved is published after its commit
(``bzh:publish-after-commit``): a reorder the queue's change, a retire each moved chunk's ``edited`` change and then
the queue's once."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header, Request, Response, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.marks import IconShape
from winter_fleet.foundation.project_colors import ProjectColor
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.access import RequestAccess, anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.chunk_events import ChunkChanged
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.door import RequestDoor, change_context
from winter_fleet.hub.api.garden_frames import publish_cleared
from winter_fleet.hub.api.icon_response import icon_response, icon_responses
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.permissions import may_edit_chunks
from winter_fleet.hub.auth.reach import TENANT
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.operations.queue import QueuedProjects
from winter_fleet.hub.domain.urgency.chain import URGENCY_FIELD
from winter_fleet.hub.domain.urgency.model import (
    StatedUrgency,
    Urgency,
    UrgencyEdit,
    UrgencyInUse,
    UrgencyIsDefault,
    UrgencyMoveRefused,
    UrgencyRetired,
    UrgencyShape,
    UrgencyUnknown,
    retire_refusal,
)
from winter_fleet.hub.domain.urgency.services import UrgencyAuthoring, UrgencyLifecycle, UrgencyOrdering, UrgencyReading
from winter_fleet.hub.domain.urgency.services import UrgencyView as UrgencyRead
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.scopes.narrowed import NarrowedUrgencyReads
from winter_fleet.wire.urgency import (
    UrgenciesListView,
    UrgencyCreateRequest,
    UrgencyIconDocument,
    UrgencyIconView,
    UrgencyOrderRequest,
    UrgencyPatchRequest,
    UrgencyPositionRequest,
    UrgencyRetireRequest,
    UrgencyRetireView,
    UrgencyView,
)

router = APIRouter(
    prefix="/api/urgencies",
    tags=["urgencies"],
    dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)],
)

Reading = FromDishka[UrgencyReading]
Authoring = FromDishka[UrgencyAuthoring]
Lifecycle = FromDishka[UrgencyLifecycle]
Ordering = FromDishka[UrgencyOrdering]
Frames = FromDishka[ChunkFrameLoader]
Events = FromDishka[EventBroker]
Queued = FromDishka[QueuedProjects]

_VIEW = [Depends(gate(Permission.FLEET_VIEW, at=anywhere))]
Viewer = Annotated[ResolvedIdentity, Depends(gate(Permission.FLEET_VIEW, at=anywhere))]
Editor = Annotated[ResolvedIdentity, Depends(gate(Permission.CONFIG_EDIT))]


@inject_sync
def path_urgency(key: str, reading: Reading) -> Urgency:
    return _found(key, reading.resolve(key))


def _found(key: str, urgency: Urgency | None) -> Urgency:
    if urgency is None:
        raise ProblemHTTPException(partial(problems_admin.urgency_not_found_problem, f"unknown urgency {key!r}"))
    return urgency


PathUrgency = Annotated[Urgency, Depends(path_urgency)]


def viewed_urgency(key: str, reads: Viewed) -> Urgency:
    """The urgency a view's ``{key}`` names, read through the request's own reads."""
    return _found(key, reads.urgencies.resolve(key))


ViewedUrgency = Annotated[Urgency, Depends(viewed_urgency)]


def urgency_refusal(exc: ConfigFieldError) -> ProblemHTTPException:
    """A mint's or chunk edit's stated urgency refused, ``urgency_unknown`` or ``urgency_retired``, in the body."""
    return ProblemHTTPException(
        partial(problems_admin.config_field_invalid_problem, "body", exc.field, exc.message, exc.code)
    )


def stated_urgency(key: str | None, reading: UrgencyReading) -> Urgency | None:
    """The live urgency a mint request states by id or slug, checked before anything is written; ``None`` when it
    states none. 422 ``urgency_unknown`` or ``urgency_retired`` otherwise."""
    if key is None:
        return None
    try:
        return reading.live(URGENCY_FIELD, key)
    except (UrgencyUnknown, UrgencyRetired) as exc:
        raise urgency_refusal(exc) from exc


def resolved_urgency(key: str | None, reading: UrgencyReading) -> StatedUrgency | None:
    """The urgency a request states by id or slug, as resolved here at the edge for the domain to refuse in its own
    order; ``None`` when it states none."""
    return None if key is None else StatedUrgency(key, reading.resolve(key))


def _view(read: UrgencyRead, caller: ResolvedIdentity) -> UrgencyView:
    urgency = read.urgency
    return UrgencyView(
        urgency_id=urgency.urgency_id,
        slug=urgency.slug,
        name=urgency.name,
        color=urgency.color.value if isinstance(urgency.color, ProjectColor) else urgency.color,
        emoji=urgency.emoji,
        icon=None
        if urgency.icon is None
        else UrgencyIconView(media_type=urgency.icon.media_type.value, digest=urgency.icon.digest),
        retired=urgency.retired,
        place=read.place,
        default=read.default,
        revision=urgency.revision,
        open_chunks=read.open_chunks,
        created_at=iso_utc(urgency.created_at),
        created_by=urgency.created_by,
        retire_refusal=retire_refusal(
            urgency,
            default=read.default,
            open_chunks=read.open_chunks,
            may_control=may_edit_chunks(caller.permissions),
        ),
    )


def _shown(urgency: Urgency, reading: UrgencyReading | NarrowedUrgencyReads, caller: ResolvedIdentity) -> UrgencyView:
    return _view(reading.view(urgency), caller)


def _listing(
    reading: UrgencyReading | NarrowedUrgencyReads, caller: ResolvedIdentity, *, include_retired: bool = False
) -> UrgenciesListView:
    return UrgenciesListView(urgencies=[_view(read, caller) for read in reading.list(include_retired=include_retired)])


def _icon(document: UrgencyIconDocument | None) -> IconShape | None:
    return None if document is None else IconShape(document.media_type, document.data)


def _unprocessable(exc: ConfigFieldError) -> ProblemHTTPException:
    return ProblemHTTPException(
        partial(problems_admin.config_field_invalid_problem, "body", exc.field, exc.message, exc.code)
    )


def _revision_conflict(exc: ConfigRevisionConflict) -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems.revision_conflict_problem, str(exc)))


@router.get("", response_model=UrgenciesListView)
def list_urgencies(identity: Viewer, reads: Viewed, retired: bool = False) -> UrgenciesListView:
    """The live urgencies in order, most urgent first, the default marked; with `retired=true`, the retired ones
    too, each at its standing place. `open_chunks` counts the open chunks of the projects the caller views."""
    return _listing(reads.urgencies, identity, include_retired=retired)


@router.post("", response_model=UrgencyView, status_code=status.HTTP_201_CREATED)
@inject_sync
def create_urgency(
    request: UrgencyCreateRequest, identity: Editor, door: RequestDoor, reading: Reading, authoring: Authoring
) -> UrgencyView:
    """Create an urgency at the least urgent end, or just after `after` — first under `after: null`. 422 naming the
    field for an invalid one, `urgency_slug_taken` for a slug a live or retired urgency holds, and
    `urgency_mark_conflict` for both an emoji and an icon."""
    sent = request.model_fields_set
    shape = UrgencyShape(
        slug=request.slug,
        name=request.name if "name" in sent else UNSET,
        color=request.color if "color" in sent else UNSET,
        emoji=request.emoji if "emoji" in sent else UNSET,
        icon=_icon(request.icon) if "icon" in sent else UNSET,
    )
    try:
        after = (
            UNSET if "after" not in sent else None if request.after is None else reading.named("after", request.after)
        )
        created = authoring.create(shape, change_context(identity, door), after=after)
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    return _shown(created, reading, identity)


@router.put("/order", response_model=UrgenciesListView)
@inject_sync
def put_urgency_order(
    request: UrgencyOrderRequest,
    identity: Editor,
    door: RequestDoor,
    reading: Reading,
    ordering: Ordering,
    events: Events,
    queued: Queued,
) -> UrgenciesListView:
    """Set the whole live order, most urgent first; one that already stands writes nothing. 422
    `urgency_order_incomplete` when it leaves a live urgency out, names a retired one, or names one twice, and
    `urgency_unknown` for one the tenant does not hold."""
    try:
        named_by = reading.namer()
        named = [named_by("urgencies", key) for key in request.urgencies]
        move = ordering.set_order(named, change_context(identity, door))
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    if move is not None:
        events.publish_queue_changed(queued.moved_by(move))
    return _listing(reading, identity)


@router.post("/order/position", response_model=UrgenciesListView)
@inject_sync
def position_urgency(
    request: UrgencyPositionRequest,
    identity: Editor,
    door: RequestDoor,
    reading: Reading,
    ordering: Ordering,
    events: Events,
    queued: Queued,
) -> UrgenciesListView:
    """Move one urgency to just after `after`, or first under `after: null`; one already there writes nothing. 422
    for an urgency the tenant does not hold, a retired one, or a move after itself."""
    try:
        moving = reading.named("urgency", request.urgency)
        after = None if request.after is None else reading.named("after", request.after)
        move = ordering.move(moving, change_context(identity, door), after=after)
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    if move is not None:
        events.publish_queue_changed(queued.moved_by(move))
    return _listing(reading, identity)


@router.get("/{key}", response_model=UrgencyView)
def get_urgency(identity: Viewer, urgency: ViewedUrgency, reads: Viewed) -> UrgencyView:
    """Show an urgency by id or slug."""
    return _shown(urgency, reads.urgencies, identity)


@router.patch("/{key}", response_model=UrgencyView)
@inject_sync
def patch_urgency(
    identity: Editor,
    urgency: PathUrgency,
    request: UrgencyPatchRequest,
    door: RequestDoor,
    reading: Reading,
    authoring: Authoring,
    if_match: Annotated[int | None, Header()] = None,
) -> UrgencyView:
    """Edit the stated fields, keeping the revision on a no-op; `null` on `emoji` or `icon` clears it. 422 for a
    `slug`, for a `null` `name` or `color`, or for both marks left set; 409 on a stale `If-Match`."""
    sent = request.model_fields_set
    edit = UrgencyEdit(
        # Any stated slug is refused by the domain, a null one included.
        slug=(request.slug or "") if "slug" in sent else UNSET,
        name=request.name if "name" in sent else UNSET,
        color=request.color if "color" in sent else UNSET,
        emoji=request.emoji if "emoji" in sent else UNSET,
        icon=_icon(request.icon) if "icon" in sent else UNSET,
    )
    try:
        edited = authoring.edit(urgency, edit, change_context(identity, door), if_match=if_match)
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    return _shown(edited, reading, identity)


@router.post("/{key}/retire", response_model=UrgencyRetireView)
@inject_sync
def retire_urgency(
    identity: Editor,
    access: RequestAccess,
    urgency: PathUrgency,
    door: RequestDoor,
    reading: Reading,
    lifecycle: Lifecycle,
    frames: Frames,
    events: Events,
    request: UrgencyRetireRequest | None = None,
    if_match: Annotated[int | None, Header()] = None,
) -> UrgencyRetireView:
    """Retire an urgency, moving the open chunks it carries to `move_to`; finished chunks keep it. Retiring a
    retired urgency writes nothing. Refused in order: 409 problem type `urgency-is-default` for the tenant's
    default; 409 `urgency-in-use`, counting them in `open_chunks`, when open chunks carry it and no `move_to` is
    named; 422 `urgency_unknown`, `urgency_retired` or `urgency_move_to_self` for a `move_to` naming no urgency, a
    retired one, or this one. A retire moving open work needs `chunk:control` (403). 409 on a stale `If-Match`."""
    key = None if request is None else request.move_to
    move_to = resolved_urgency(key, reading)
    try:
        retired = lifecycle.retire(
            urgency,
            change_context(identity, door),
            move_to=move_to,
            may_control=access.allows(Permission.CHUNK_CONTROL, TENANT),
            if_match=if_match,
        )
    except UrgencyIsDefault as exc:
        raise ProblemHTTPException(partial(problems_admin.urgency_is_default_problem, str(exc), exc.slug)) from exc
    except UrgencyInUse as exc:
        raise ProblemHTTPException(
            partial(problems_admin.urgency_in_use_problem, str(exc), exc.slug, exc.open_chunks)
        ) from exc
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except UrgencyMoveRefused:
        access.require(Permission.CHUNK_CONTROL, TENANT)
        raise
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    if retired.moved:
        states = frames.states(retired.moved)
        for chunk_id, state in states.items():
            ChunkChanged.of(frames, chunk_id, prev_status=state.facts.status().value).publish_from(
                state, cause="edited"
            )
        chunks = [state.chunk for state in states.values()]
        events.publish_queue_changed(chunk.project_id for chunk in chunks if chunk is not None)
    publish_cleared(events, retired.cleared, by=identity.username)
    view = _shown(retired.urgency, reading, identity)
    return UrgencyRetireView(**view.model_dump(), moved_chunks=len(retired.moved))


@router.post("/{key}/enable", response_model=UrgencyView)
@inject_sync
def enable_urgency(
    identity: Editor,
    urgency: PathUrgency,
    door: RequestDoor,
    reading: Reading,
    lifecycle: Lifecycle,
    if_match: Annotated[int | None, Header()] = None,
) -> UrgencyView:
    """Bring a retired urgency back at its standing place in the order; it moves no chunk back. Enabling a live one
    writes nothing. 409 on a stale `If-Match`."""
    try:
        enabled = lifecycle.enable(urgency, change_context(identity, door), if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    return _shown(enabled, reading, identity)


def _no_icon(urgency: Urgency) -> ProblemHTTPException:
    return ProblemHTTPException(
        partial(problems_admin.urgency_icon_not_found_problem, f"urgency {urgency.slug} carries no icon")
    )


@router.get(
    "/{key}/icon",
    response_class=Response,
    dependencies=_VIEW,
    responses=icon_responses("The urgency's icon"),
)
def get_urgency_icon(urgency: ViewedUrgency, request: Request, reads: Viewed) -> object:
    """The urgency's icon, served with its media type, its digest as the entity tag, and a policy that lets no browser
    run it; 304 when `If-None-Match` names the digest, answered without reading the icon's bytes. 404 when the
    urgency carries none."""
    if urgency.icon is None:
        raise _no_icon(urgency)
    served = icon_response(urgency.icon.digest, request, lambda: reads.urgencies.icon(urgency))
    if served is None:
        raise _no_icon(urgency)
    return served
