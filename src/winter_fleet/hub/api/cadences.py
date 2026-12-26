"""Cadence routes — create, list, read, edit, retire, and enable.

A cadence's slug is unique only within its project: the create and the project's listing sit under
``/api/projects/{project}``; the un-nested listing reads the whole tenant or the project ``?project=`` names. Routes
keyed by ``cadence_id`` need no project, since the id settles it.

The controller stays read-only (``bzh:controller-read-only``), resolving a ``cadence_id`` before delegating to the
domain. Every write needs ``cadence:edit``, carries the request's :class:`ChangeContext` and an optional
``If-Match`` (``bzh:configured-record``), and tells the domain whether the caller may admit work — ``chunk:control``
in the cadence's project — which a write leaving the cadence promoting its runs needs. Every view carries the
cadence's attention, resolved in bulk."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Annotated, Literal

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.cadence_anchor import CadenceAnchor
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems, problems_garden
from winter_fleet.hub.api.access import Access, RequestAccess, anywhere, gate, project_path
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.door import RequestDoor, change_context
from winter_fleet.hub.api.garden_frames import publish_written
from winter_fleet.hub.api.locators import in_projects, listed_projects, of_cadence, store_project
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_label_fields import ProjectLabelFields
from winter_fleet.hub.api.project_labels import ProjectLabels
from winter_fleet.hub.api.project_params import PathProject, QueryProject
from winter_fleet.hub.api.urgency_refs import urgency_slug
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import AllProjects
from winter_fleet.hub.auth.reach import Project as ProjectArea
from winter_fleet.hub.domain.cadence.model import (
    ALL_SCOPES,
    Attention,
    Cadence,
    CadenceAdmissionRefused,
    CadenceEdit,
    CadenceShape,
    CadenceSlugTakenError,
    Chore,
    ChoreShape,
    ScheduleShape,
    ScopeSelection,
)
from winter_fleet.hub.domain.cadence.ports import IReadCadenceRepository
from winter_fleet.hub.domain.cadence.services import (
    CadenceAuthoring,
    CadenceLifecycle,
    CadenceReading,
    ErrandView,
)
from winter_fleet.hub.domain.cadence.services import CadenceView as CadenceRead
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.wire.cadence import (
    CadenceAttentionView,
    CadenceCreateRequest,
    CadenceDocument,
    CadenceEditRequest,
    CadenceErrandView,
    CadenceLifecycleRequest,
    CadenceScheduleDocument,
    CadenceScheduleView,
    CadenceView,
    ChoreDocument,
    ChoreView,
    ErrandCountsView,
    ErrandRunView,
)

_GUARDS = [Depends(reject_runner_principal), Depends(tenant_bound)]
router = APIRouter(prefix="/api", tags=["cadences"], dependencies=_GUARDS)
project_router = APIRouter(prefix="/api/projects/{project}", tags=["cadences"], dependencies=_GUARDS)

_EDIT = Depends(gate(Permission.CADENCE_EDIT, at=of_cadence))

Cadences = FromDishka[IReadCadenceRepository]
Reading = FromDishka[CadenceReading]
Authoring = FromDishka[CadenceAuthoring]
Lifecycle = FromDishka[CadenceLifecycle]
Urgencies = FromDishka[UrgencyReading]
ProjectReads = FromDishka[IReadProjectRepository]
Events = FromDishka[EventBroker]


def schedule_shape(schedule: CadenceScheduleDocument | None) -> ScheduleShape | None:
    """The schedule table a request or document entry states, ``None`` when it states none."""
    return None if schedule is None else ScheduleShape(schedule.cron, schedule.zone)


#: Turns the key a chore's ``urgency`` names, on its field, into the urgency's id.
UrgencyNamer = Callable[[str, str], UrgencyId]


def chore_shapes(chores: Sequence[ChoreDocument], urgency: UrgencyNamer | None = None) -> tuple[ChoreShape, ...]:
    """The chores a request or document entry states, in the order written, each chore's ``urgency`` resolved by
    ``urgency``; without one — a document, whose apply resolves them — each chore names none."""
    return tuple(
        ChoreShape(
            key=chore.key,
            routine=chore.routine,
            scopes=chore.scopes,
            mode=None if chore.mode is None else chore.mode.value,
            note=chore.note,
            promote=chore.promote,
            urgency_id=None
            if chore.urgency is None or urgency is None
            else urgency(f"chores[{index}].urgency", chore.urgency),
        )
        for index, chore in enumerate(chores)
    )


def cadence_shape(document: CadenceDocument, urgency: UrgencyNamer | None = None) -> CadenceShape:
    """The create shape a request or document entry states."""
    return CadenceShape(
        slug=document.slug,
        name=document.name,
        schedule=schedule_shape(document.schedule),
        spacing=document.spacing,
        anchor=document.anchor,
        chores=chore_shapes(document.chores, urgency),
    )


def _named_urgency(urgencies: UrgencyReading) -> UrgencyNamer:
    """A request names an urgency by id or slug: each resolves to the id of the urgency the tenant holds, and one
    naming none is refused ``urgency_unknown``."""
    named = urgencies.namer()
    return lambda field, key: named(field, key).urgency_id


def chore_scopes(chore: Chore) -> Literal["all"] | list[str] | None:
    """A chore's scopes in the shape a document writes them: ``"all"``, the listed slugs, or ``None``."""
    selection = chore.spec.selection
    if selection is ScopeSelection.ALL:
        return ALL_SCOPES
    return list(chore.spec.scopes) if selection is ScopeSelection.LISTED else None


def _attention_view(item: Attention) -> CadenceAttentionView:
    return CadenceAttentionView(reason=item.reason, chore=item.chore, scope=item.scope)


def _errand_view(row: ErrandView) -> CadenceErrandView:
    run = None if row.last_run is None else row.last_run.run
    holder = None if run is None else run.holder
    return CadenceErrandView(
        chore=row.errand.chore.key,
        scope=row.errand.scope_slug,
        state=row.state,
        attention=[_attention_view(a) for a in row.stopping],
        last_run=None
        if run is None
        else ErrandRunView(
            chunk_id=None if holder is None else holder.chunk_id,
            status=None if holder is None else holder.status,
            scheduled_at=iso_utc(run.minted_at),
            started_at=None if holder is None or holder.started_at is None else iso_utc(holder.started_at),
            finished_at=None if (finished := run.anchored_at(CadenceAnchor.FINISHED)) is None else iso_utc(finished),
        ),
        due_at=None if row.due_at is None else iso_utc(row.due_at),
    )


def _cadence_view(read: CadenceRead, labels: ProjectLabelFields, urgencies: Mapping[UrgencyId, Urgency]) -> CadenceView:
    cadence = read.cadence
    rhythm = cadence.rhythm
    anchor = rhythm.effective_anchor()
    return CadenceView(
        cadence_id=cadence.cadence_id,
        slug=cadence.slug,
        name=cadence.name,
        schedule=None
        if rhythm.schedule is None
        else CadenceScheduleView(cron=rhythm.schedule.cron, zone=rhythm.schedule.zone),
        spacing_minutes=None if rhythm.spacing is None else rhythm.spacing.minutes,
        anchor=anchor,
        chores=[
            ChoreView(
                chore_id=chore.chore_id,
                key=chore.key,
                routine=chore.spec.routine_slug,
                scopes=chore_scopes(chore),
                mode=chore.spec.mode,
                note=chore.spec.note,
                promote=chore.spec.promote,
                scopes_set_at=iso_utc(chore.scopes_set_at),
                urgency=urgency_slug(chore.spec.urgency_id, urgencies),
            )
            for chore in cadence.chores
        ],
        attention=[_attention_view(a) for a in read.attention],
        errand_counts=ErrandCountsView(**{state.value: count for state, count in read.errand_counts.items()}),
        next_moments=[iso_utc(moment) for moment in read.next_moments],
        created_at=iso_utc(cadence.created_at),
        retired=cadence.retired,
        revision=cadence.revision,
        **labels,
    )


def _labelled(
    cadence: Cadence, reading: CadenceReading, projects: IReadProjectRepository, urgencies: UrgencyReading
) -> CadenceView:
    """``cadence``'s view as a write left it, labelled from one read of its project."""
    read = reading.view(cadence)
    return _cadence_view(
        read, ProjectLabels.read(projects, [cadence.project_id]).fields(cadence.project_id), urgencies.by_id()
    )


def _listing(
    reading: CadenceReading,
    projects: IReadProjectRepository,
    urgencies: UrgencyReading,
    within: AllProjects | frozenset[ProjectId],
    *,
    include_retired: bool,
) -> list[CadenceView]:
    reads = [
        r
        for r in reading.list_cadences(store_project(within), include_retired=include_retired)
        if in_projects(within, r.cadence.project_id)
    ]
    labels = ProjectLabels.read(projects, (r.cadence.project_id for r in reads))
    by_id = urgencies.by_id()
    return [_cadence_view(r, labels.fields(r.cadence.project_id), by_id) for r in reads]


def _unprocessable(exc: ConfigFieldError) -> HTTPException:
    return ProblemHTTPException(partial(problems_garden.config_field_invalid_problem, exc.field, exc.message, exc.code))


def _revision_conflict(exc: ConfigRevisionConflict) -> HTTPException:
    return ProblemHTTPException(partial(problems.revision_conflict_problem, str(exc)))


def _may_admit(access: Access, project_id: str) -> bool:
    """Whether the caller may admit work in ``project_id`` — ``chunk:control`` there — which a write leaving a
    cadence promoting its runs asks for beside ``cadence:edit``."""
    return access.allows(Permission.CHUNK_CONTROL, ProjectArea(ProjectId(project_id)))


def admission_refused(exc: CadenceAdmissionRefused, access: Access) -> HTTPException:
    """403 for a write leaving a cadence promoting its runs, by a caller who may not admit work."""
    return access.refusing(
        ProblemHTTPException(partial(problems_garden.cadence_admission_refused_problem, str(exc))),
        Permission.CHUNK_CONTROL,
    )


def _cadence_or_404(cadence_id: str, cadences: IReadCadenceRepository) -> Cadence:
    cadence = cadences.get(cadence_id)
    if cadence is None:
        raise ProblemHTTPException(partial(problems_garden.cadence_not_found_problem, f"unknown cadence {cadence_id}"))
    return cadence


def _create(
    request: CadenceCreateRequest,
    access: Access,
    door: RequestDoor,
    authoring: CadenceAuthoring,
    reading: CadenceReading,
    urgencies: UrgencyReading,
    project: Project,
    events: EventBroker,
) -> CadenceView:
    identity = access.identity
    try:
        cadence = authoring.create(
            cadence_shape(request, _named_urgency(urgencies)),
            project=project,
            ctx=change_context(identity, door),
            may_admit=_may_admit(access, project.project_id),
        )
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except CadenceSlugTakenError as exc:
        raise ProblemHTTPException(partial(problems_garden.cadence_slug_taken_problem, str(exc))) from exc
    except CadenceAdmissionRefused as exc:
        raise admission_refused(exc, access) from exc
    events.publish_garden_changed(
        cadence.cadence_id, kind="cadence-created", project_id=cadence.project_id, by=identity.username
    )
    read = reading.view(cadence)
    return _cadence_view(read, ProjectLabels.of_project(project).fields(cadence.project_id), urgencies.by_id())


@project_router.post(
    "/cadences",
    response_model=CadenceView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(gate(Permission.CADENCE_EDIT, at=project_path))],
)
@inject_sync
def create_project_cadence(
    request: CadenceCreateRequest,
    access: RequestAccess,
    door: RequestDoor,
    authoring: Authoring,
    reading: Reading,
    urgencies: Urgencies,
    project: PathProject,
    events: Events,
) -> CadenceView:
    """Create a cadence in the project. 422 naming the field on a shape that cannot mean anything — no schedule and
    no spacing, a malformed cron, zone, spacing, anchor, or chore — or on a slug the project already holds; 403 when
    it would keep a promoting chore and the caller may not promote chunks; 404 on an unknown project. A chore whose
    routine or scopes do not resolve is accepted, and shown in the cadence's `attention`; a chore's `urgency`, by id
    or slug, is refused 422 `urgency_unknown` or `urgency_retired` when it names no urgency or a retired one."""
    return _create(request, access, door, authoring, reading, urgencies, project, events)


@router.get(
    "/cadences",
    response_model=list[CadenceView],
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def list_cadences(
    access: RequestAccess,
    reading: Reading,
    projects: ProjectReads,
    urgencies: Urgencies,
    project: QueryProject,
    include_retired: Annotated[bool, Query()] = False,
) -> list[CadenceView]:
    """Every cadence with its attention, newest first — of the project `?project=` names, else of every project the
    caller views; a retired cadence excluded by default, included and marked when `include_retired`."""
    within = listed_projects(access, Permission.FLEET_VIEW, project)
    return _listing(reading, projects, urgencies, within, include_retired=include_retired)


@project_router.get(
    "/cadences",
    response_model=list[CadenceView],
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=project_path))],
)
@inject_sync
def list_project_cadences(
    reading: Reading,
    projects: ProjectReads,
    urgencies: Urgencies,
    project: PathProject,
    include_retired: Annotated[bool, Query()] = False,
) -> list[CadenceView]:
    """Every cadence of the project with its attention, newest first — a retired cadence excluded by default,
    included and marked when `include_retired`; 404 on an unknown project."""
    return _listing(reading, projects, urgencies, frozenset({project.project_id}), include_retired=include_retired)


@router.get(
    "/cadences/{cadence_id}",
    response_model=CadenceView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_cadence))],
)
@inject_sync
def get_cadence(cadence_id: str, reading: Reading, projects: ProjectReads, urgencies: Urgencies) -> CadenceView:
    """One cadence's whole record with its attention; 404 on an unknown id."""
    read = reading.show(cadence_id)
    if read is None:
        raise ProblemHTTPException(partial(problems_garden.cadence_not_found_problem, f"unknown cadence {cadence_id}"))
    labels = ProjectLabels.read(projects, [read.cadence.project_id])
    return _cadence_view(read, labels.fields(read.cadence.project_id), urgencies.by_id())


@router.get(
    "/cadences/{cadence_id}/errands",
    response_model=list[CadenceErrandView],
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_cadence))],
)
@inject_sync
def list_cadence_errands(cadence_id: str, cadences: Cadences, reading: Reading) -> list[CadenceErrandView]:
    """Every errand of the cadence — each chore over each scope — with its state (`due`, `running`, `waiting`, or
    `stopped`), the attention that stops it, its last run, and when it is next due (`due_at`, null while running
    or stopped), chore by chore in cadence order and by scope slug within a chore; 404 on an unknown id. A retired
    cadence's errands are all `stopped`."""
    cadence = _cadence_or_404(cadence_id, cadences)
    return [_errand_view(row) for row in reading.errands(cadence)]


def _cadence_edit(request: CadenceEditRequest, urgencies: UrgencyReading) -> CadenceEdit:
    """The sparse edit ``request`` states — only its present fields."""
    stated = request.model_fields_set
    return CadenceEdit(
        name=request.name if "name" in stated else UNSET,
        schedule=schedule_shape(request.schedule) if "schedule" in stated else UNSET,
        spacing=request.spacing if "spacing" in stated else UNSET,
        anchor=request.anchor if "anchor" in stated else UNSET,
        chores=(
            chore_shapes(CadenceEdit.stated_chores(request.chores), _named_urgency(urgencies))
            if "chores" in stated
            else UNSET
        ),
    )


@router.patch("/cadences/{cadence_id}", response_model=CadenceView)
@inject_sync
def edit_cadence(
    cadence_id: str,
    request: CadenceEditRequest,
    identity: Annotated[ResolvedIdentity, _EDIT],
    access: RequestAccess,
    door: RequestDoor,
    cadences: Cadences,
    authoring: Authoring,
    reading: Reading,
    projects: ProjectReads,
    urgencies: Urgencies,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> CadenceView:
    """Apply only the fields present; chores match the stored ones by key, keeping their ids, and `null` clears
    `schedule`, `spacing`, or `anchor`. A no-op writes nothing. 404 unknown id; 422 naming the field on a `null` name
    or chore list, a meaningless merged shape, or a chore `urgency` unknown or retired; 403 keeping a promoting chore
    live without promote rights; 409 stale `If-Match`."""
    cadence = _cadence_or_404(cadence_id, cadences)
    try:
        edited = authoring.edit(
            cadence,
            _cadence_edit(request, urgencies),
            change_context(identity, door),
            may_admit=_may_admit(access, cadence.project_id),
            if_match=if_match,
        )
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    except CadenceAdmissionRefused as exc:
        raise admission_refused(exc, access) from exc
    publish_written(events, cadence_id, cadence, edited, kind="cadence-edited", by=identity.username)
    return _labelled(edited, reading, projects, urgencies)


@router.post("/cadences/{cadence_id}/retire", response_model=CadenceView, status_code=status.HTTP_202_ACCEPTED)
@inject_sync
def retire_cadence(
    cadence_id: str,
    request: CadenceLifecycleRequest,
    identity: Annotated[ResolvedIdentity, _EDIT],
    door: RequestDoor,
    cadences: Cadences,
    lifecycle: Lifecycle,
    reading: Reading,
    projects: ProjectReads,
    urgencies: Urgencies,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> CadenceView:
    """Retire a cadence — a reversible brake: a retired cadence mints nothing. Retiring a retired cadence writes
    nothing. 404 on an unknown id, 409 on a stale `If-Match`."""
    cadence = _cadence_or_404(cadence_id, cadences)
    try:
        retired = lifecycle.retire(cadence, change_context(identity, door), by=identity.user_id, if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    publish_written(events, cadence_id, cadence, retired, kind="cadence-retired", by=identity.username)
    return _labelled(retired, reading, projects, urgencies)


@router.post("/cadences/{cadence_id}/enable", response_model=CadenceView, status_code=status.HTTP_202_ACCEPTED)
@inject_sync
def enable_cadence(
    cadence_id: str,
    request: CadenceLifecycleRequest,
    identity: Annotated[ResolvedIdentity, _EDIT],
    access: RequestAccess,
    door: RequestDoor,
    cadences: Cadences,
    lifecycle: Lifecycle,
    reading: Reading,
    projects: ProjectReads,
    urgencies: Urgencies,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> CadenceView:
    """Re-enable a retired cadence; enabling an enabled one writes nothing. 404 on an unknown id; 403 when it keeps
    a promoting chore and the caller may not promote chunks; 409 on a stale `If-Match`."""
    cadence = _cadence_or_404(cadence_id, cadences)
    try:
        enabled = lifecycle.enable(
            cadence,
            change_context(identity, door),
            by=identity.user_id,
            may_admit=_may_admit(access, cadence.project_id),
            if_match=if_match,
        )
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    except CadenceAdmissionRefused as exc:
        raise admission_refused(exc, access) from exc
    publish_written(events, cadence_id, cadence, enabled, kind="cadence-enabled", by=identity.username)
    return _labelled(enabled, reading, projects, urgencies)
