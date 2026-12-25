"""Routine routes — create, list, read, edit, retire, enable, run, trend, and sweep.

A routine's slug is unique only within its project: the create and the project's listing sit under
``/api/projects/{project}``. The un-nested listing reads the whole tenant or the project ``?project=``
names; the un-nested create stays as a deprecated alias acting in the call's project. Routes keyed by
``routine_id`` keep their paths, since the id settles the project.

The controller stays read-only (``bzh:controller-read-only``), resolving a ``routine_id``
before delegating to the domain. Every write carries the request's :class:`ChangeContext`
and an optional ``If-Match`` (``bzh:configured-record``). ``GET /routines/trend`` is declared ahead of ``GET
/routines/{routine_id}`` so the literal path wins; ``sweeps`` nests under a resolved id."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.garden_proposals import GardenProposalOrigin
from winter_fleet.foundation.instants import as_utc, iso_utc
from winter_fleet.hub.api import chunk_events, problems, problems_garden
from winter_fleet.hub.api.access import RequestAccess, anywhere, gate, project_path, the_calls_project
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.chunk_views import ingest_conflict_refusal
from winter_fleet.hub.api.door import RequestDoor, change_context
from winter_fleet.hub.api.garden_frames import publish_written
from winter_fleet.hub.api.locators import in_projects, listed_projects, of_routine, store_project
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_label_fields import ProjectLabelFields
from winter_fleet.hub.api.project_labels import ProjectLabels
from winter_fleet.hub.api.project_params import CallProject, PathProject, QueryProject, project_of_call
from winter_fleet.hub.api.urgencies import stated_urgency, urgency_refusal
from winter_fleet.hub.api.urgency_refs import urgency_slug
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import AllProjects
from winter_fleet.hub.auth.reach import Project as ProjectArea
from winter_fleet.hub.domain.cadence.kept_by import KeptBy
from winter_fleet.hub.domain.cadence.services import CadenceReading
from winter_fleet.hub.domain.chunk.ingest import IngestConflict
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.garden.findings.trend import GardenTrendService, Trend, TrendWindow
from winter_fleet.hub.domain.garden.proposals.model import GardenProposalCounts, IReadGardenProposalRepository
from winter_fleet.hub.domain.garden.routines import (
    DEFAULT_URGENCY_FIELD,
    IReadRoutineRepository,
    IReadRoutineScopeRepository,
    Routine,
    RoutineAuthoring,
    RoutineDefaultScopeUnlinkError,
    RoutineEdit,
    RoutineGraphUnresolvedError,
    RoutineLifecycle,
    RoutineScopeMembership,
    RoutineScopeOtherProject,
    RoutineSlugError,
    RoutineSlugImmutableError,
    RoutineSlugTakenError,
)
from winter_fleet.hub.domain.garden.runs.baselines import RoutineBaseline, RoutineBaselineService
from winter_fleet.hub.domain.garden.runs.run import (
    RoutineRetiredError,
    RunResult,
    RunService,
    ScopeNotRelatedError,
    ScopeRetiredError,
)
from winter_fleet.hub.domain.garden.runs.sweeps import GardenSweeps, GardenSweepsService, SweepWindow
from winter_fleet.hub.domain.garden.runs.window import InvalidWindowError, require_until_after_since
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository, Scope, ScopeSlug, ScopeSlugError
from winter_fleet.hub.domain.graph.harnesses import InvalidHarnesses
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId
from winter_fleet.hub.domain.urgency.chain import ChainLinks, resolve_chain
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId, UrgencyRetired, UrgencyUnknown
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry
from winter_fleet.wire.garden_proposal_counts import GardenProposalCountsRowView, GardenProposalCountsView
from winter_fleet.wire.garden_sweeps import GardenSweepsView, MeasurementReadingView, ScopeSweepView
from winter_fleet.wire.garden_trend import TrendAgeView, TrendPeriodView, TrendView
from winter_fleet.wire.routine import (
    KeptByView,
    RoutineBaselineRepoView,
    RoutineBaselineView,
    RoutineCreateRequest,
    RoutineEditRequest,
    RoutineLifecycleRequest,
    RoutineRunRequest,
    RoutineRunResponse,
    RoutineView,
)
from winter_fleet.wire.urgency import UrgencyRef

_GUARDS = [Depends(reject_runner_principal), Depends(tenant_bound)]
router = APIRouter(prefix="/api", tags=["routines"], dependencies=_GUARDS)
project_router = APIRouter(prefix="/api/projects/{project}", tags=["routines"], dependencies=_GUARDS)
Routines = FromDishka[IReadRoutineRepository]
Scopes = FromDishka[IReadScopeRepository]
RoutineScopes = FromDishka[IReadRoutineScopeRepository]
Proposals = FromDishka[IReadGardenProposalRepository]
ProjectReads = FromDishka[IReadProjectRepository]
Events = FromDishka[EventBroker]
Urgencies = FromDishka[UrgencyReading]
Cadences = FromDishka[CadenceReading]
Authoring = FromDishka[RoutineAuthoring]
Lifecycle = FromDishka[RoutineLifecycle]
Membership = FromDishka[RoutineScopeMembership]
Baselines = FromDishka[RoutineBaselineService]


def _routine_view(
    routine: Routine,
    labels: ProjectLabelFields,
    urgencies: Mapping[UrgencyId, Urgency],
    keeping: tuple[KeptBy, ...],
    default_id: UrgencyId,
) -> RoutineView:
    return RoutineView(
        routine_id=routine.routine_id,
        slug=routine.slug,
        name=routine.name,
        graph_name=routine.graph_name,
        default_scope_slug=routine.default_scope_slug,
        default_model=list(routine.default_model),
        default_effort=routine.default_effort,
        default_harnesses=list(routine.default_harnesses),
        default_urgency=urgency_slug(routine.default_urgency_id, urgencies),
        effective_urgency=effective_urgency(routine, urgencies, default_id),
        created_at=iso_utc(routine.created_at),
        retired=routine.retired,
        revision=routine.revision,
        kept_by=[
            KeptByView(
                cadence_slug=k.cadence_slug,
                cadence_name=k.cadence_name,
                chore_key=k.chore_key,
                next_moment=None if k.next_moment is None else iso_utc(k.next_moment),
            )
            for k in keeping
        ],
        **labels,
    )


def effective_urgency(
    routine: Routine, urgencies: Mapping[UrgencyId, Urgency], default_id: UrgencyId
) -> UrgencyRef | None:
    """The urgency a run of ``routine`` mints at when the run names none, resolved through the chain against the
    tenant's urgency set read once per response; ``None`` when the tenant's default cannot be resolved live."""
    routine_link = None if routine.default_urgency_id is None else urgencies[routine.default_urgency_id]
    try:
        resolved = resolve_chain(ChainLinks(routine=routine_link), urgencies[default_id])
    except UrgencyRetired:
        return None
    return UrgencyRef(urgency_id=resolved.urgency_id, slug=resolved.slug)


def _labelled(
    routine: Routine, projects: IReadProjectRepository, urgencies: UrgencyReading, cadences: CadenceReading
) -> RoutineView:
    """``routine``'s view, labelled from one read of its project."""
    return _routine_view(
        routine,
        ProjectLabels.read(projects, [routine.project_id]).fields(routine.project_id),
        urgencies.by_id(),
        _keeping(routine, cadences),
        urgencies.default_id(),
    )


def _keeping(routine: Routine, cadences: CadenceReading) -> tuple[KeptBy, ...]:
    return cadences.kept_by([routine], project_id=routine.project_id)[routine.routine_id]


def _listing(
    routines: IReadRoutineRepository,
    projects: IReadProjectRepository,
    urgencies: UrgencyReading,
    cadences: CadenceReading,
    within: AllProjects | frozenset[ProjectId],
    *,
    include_retired: bool,
) -> list[RoutineView]:
    project_id = store_project(within)
    listed = [
        r
        for r in routines.list_all(project_id)
        if (include_retired or not r.retired) and in_projects(within, r.project_id)
    ]
    labels = ProjectLabels.read(projects, (r.project_id for r in listed))
    by_id = urgencies.by_id()
    keeping = cadences.kept_by(listed, project_id=project_id)
    default_id = urgencies.default_id()
    return [_routine_view(r, labels.fields(r.project_id), by_id, keeping[r.routine_id], default_id) for r in listed]


def _unprocessable(exc: ConfigFieldError) -> HTTPException:
    return ProblemHTTPException(partial(problems_garden.config_field_invalid_problem, exc.field, exc.message, exc.code))


def _revision_conflict(exc: ConfigRevisionConflict) -> HTTPException:
    return ProblemHTTPException(partial(problems.revision_conflict_problem, str(exc)))


def _definition_refusal(exc: Exception) -> HTTPException:
    """A malformed scope slug is the scope's refusal; every other refused definition is the routine's own."""
    if isinstance(exc, ScopeSlugError):
        return ProblemHTTPException(partial(problems_garden.scope_slug_invalid_problem, str(exc)))
    return ProblemHTTPException(partial(problems_garden.routine_definition_invalid_problem, str(exc)))


def _routine_or_404(routine_id: str, routines: IReadRoutineRepository) -> Routine:
    routine = routines.get(routine_id)
    if routine is None:
        raise ProblemHTTPException(
            partial(problems_garden.routine_not_found_problem, f"unknown routine {routine_id}", 404)
        )
    return routine


def _create(
    request: RoutineCreateRequest,
    identity: ResolvedIdentity,
    door: RequestDoor,
    authoring: RoutineAuthoring,
    urgencies: UrgencyReading,
    cadences: CadenceReading,
    project: Project,
    events: EventBroker,
) -> RoutineView:
    try:
        slug = ScopeSlug.parse(request.default_scope_slug)
        urgency = (
            None if request.default_urgency is None else urgencies.named(DEFAULT_URGENCY_FIELD, request.default_urgency)
        )
        routine = authoring.create(
            project=project,
            slug=request.slug,
            name=request.name,
            graph_name=request.graph_name,
            default_scope_slug=slug,
            ctx=change_context(identity, door),
            default_model=request.default_model,
            default_effort=request.default_effort,
            default_harnesses=request.default_harnesses,
            default_urgency=urgency,
        )
    except (
        ScopeSlugError,
        RoutineSlugError,
        RoutineSlugTakenError,
        RoutineGraphUnresolvedError,
        RoutineScopeOtherProject,
        InvalidHarnesses,
    ) as exc:
        raise _definition_refusal(exc) from exc
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    events.publish_garden_changed(
        routine.routine_id, kind="routine-created", project_id=routine.project_id, by=identity.username
    )
    return _routine_view(
        routine,
        ProjectLabels.of_project(project).fields(routine.project_id),
        urgencies.by_id(),
        _keeping(routine, cadences),
        urgencies.default_id(),
    )


@router.post("/routines", response_model=RoutineView, status_code=status.HTTP_201_CREATED, deprecated=True)
@inject_sync
def create_routine(
    request: RoutineCreateRequest,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.ROUTINE_EDIT, at=the_calls_project))],
    access: RequestAccess,
    door: RequestDoor,
    authoring: Authoring,
    urgencies: Urgencies,
    cadences: Cadences,
    project: CallProject,
    events: Events,
) -> RoutineView:
    """Mint a routine in the call's project, its default scope resolved or minted there; 422 on a duplicate slug
    in the project, a malformed default scope slug, or a graph name with no enabled mint. Deprecated: `POST
    /api/projects/{project}/routines`."""
    access.require(Permission.ROUTINE_EDIT, ProjectArea(project.project_id))
    return _create(request, identity, door, authoring, urgencies, cadences, project, events)


@project_router.post("/routines", response_model=RoutineView, status_code=status.HTTP_201_CREATED)
@inject_sync
def create_project_routine(
    request: RoutineCreateRequest,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.ROUTINE_EDIT, at=project_path))],
    door: RequestDoor,
    authoring: Authoring,
    urgencies: Urgencies,
    cadences: Cadences,
    project: PathProject,
    events: Events,
) -> RoutineView:
    """Mint a routine in the project, its default scope resolved or minted there; 422 on a duplicate slug in the
    project, a malformed default scope slug, or a graph name with no enabled mint, and 422 `urgency_unknown` or
    `urgency_retired` on a `default_urgency` naming no urgency or a retired one; 404 on an unknown project."""
    return _create(request, identity, door, authoring, urgencies, cadences, project, events)


@router.get(
    "/routines", response_model=list[RoutineView], dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))]
)
@inject_sync
def list_routines(
    access: RequestAccess,
    routines: Routines,
    projects: ProjectReads,
    urgencies: Urgencies,
    cadences: Cadences,
    project: QueryProject,
    include_retired: Annotated[bool, Query()] = False,
) -> list[RoutineView]:
    """Every routine, newest first — of the project `?project=` names, else of every project; a retired routine
    excluded by default, included and marked when ``include_retired``."""
    within = listed_projects(access, Permission.FLEET_VIEW, project)
    return _listing(routines, projects, urgencies, cadences, within, include_retired=include_retired)


@project_router.get(
    "/routines", response_model=list[RoutineView], dependencies=[Depends(gate(Permission.FLEET_VIEW, at=project_path))]
)
@inject_sync
def list_project_routines(
    routines: Routines,
    projects: ProjectReads,
    urgencies: Urgencies,
    cadences: Cadences,
    project: PathProject,
    include_retired: Annotated[bool, Query()] = False,
) -> list[RoutineView]:
    """Every routine of the project, newest first — a retired routine excluded by default, included and marked
    when ``include_retired``; 404 on an unknown project."""
    return _listing(
        routines, projects, urgencies, cadences, frozenset({project.project_id}), include_retired=include_retired
    )


def _parse_instant(value: str, *, field: str) -> datetime:
    try:
        return as_utc(datetime.fromisoformat(value))
    except ValueError as exc:
        raise ProblemHTTPException(
            partial(problems_garden.garden_window_invalid_problem, f"{field} {value!r} is not a valid ISO-8601 instant")
        ) from exc


def _trend_view(trend: Trend) -> TrendView:
    return TrendView(
        routine_name=trend.routine_name,
        since=iso_utc(trend.since),
        until=iso_utc(trend.until),
        period_days=trend.period_days,
        periods=[
            TrendPeriodView(
                period_start=iso_utc(p.period_start),
                period_end=iso_utc(p.period_end),
                created=p.created,
                exits=p.exits,
                outflow=p.outflow,
                withdrawn=p.withdrawn,
                reopened=p.reopened,
            )
            for p in trend.periods
        ],
        age=TrendAgeView(
            boundary=iso_utc(trend.age.boundary),
            recent=trend.age.recent,
            older=trend.age.older,
            unattributed=trend.age.unattributed,
        ),
    )


@router.get(
    "/routines/trend", response_model=TrendView, dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))]
)
@inject_sync
def routine_trend(
    access: RequestAccess,
    trends: FromDishka[GardenTrendService],
    routines: Routines,
    projects: ProjectReads,
    project: QueryProject,
    routine: Annotated[str, Query()],
    since: Annotated[str, Query()],
    introduced_boundary: Annotated[str, Query()],
    clock: FromDishka[IClock],
    until: Annotated[str | None, Query()] = None,
    period_days: Annotated[int, Query()] = 7,
) -> TrendView:
    """`routine`'s finding inflow-against-outflow over `[since, until)`, `until` defaulting to now: per
    `period_days`-wide period, findings created and per-kind exit counts, the outflow/
    withdrawn roll-ups, and the age cut against `introduced_boundary`. `routine` is read in the project
    `?project=` names, else in the call's project (the tenant's only one, else `422 project_required`). 404 on an
    unknown routine slug in that project; 422 on a malformed instant, a non-positive `period_days`, a
    non-positive span, or a span/`period_days` pair bucketing past the period cap."""
    project_id = project if project is not None else project_of_call(projects, access).project_id
    listed_projects(access, Permission.FLEET_VIEW, ProjectId(project_id))
    found = routines.get_by_slug(project_id, routine)
    if found is None:
        raise ProblemHTTPException(
            partial(problems_garden.routine_not_found_problem, f"unknown routine {routine!r}", 404)
        )
    parsed_since = _parse_instant(since, field="since")
    parsed_until = clock.now() if until is None else _parse_instant(until, field="until")
    parsed_boundary = _parse_instant(introduced_boundary, field="introduced_boundary")
    try:
        window = TrendWindow.of(
            since=parsed_since, until=parsed_until, introduced_boundary=parsed_boundary, period_days=period_days
        )
    except InvalidWindowError as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_window_invalid_problem, str(exc))) from exc
    return _trend_view(trends.trend(found, window))


def _proposal_counts_row_view(counts: GardenProposalCounts, labels: ProjectLabelFields) -> GardenProposalCountsRowView:
    return GardenProposalCountsRowView.model_validate(
        {
            "origin": counts.origin,
            "routine_name": counts.routine_name,
            "class": counts.class_,
            "open": counts.open,
            "passed": counts.passed,
            "accepted_with_item": counts.accepted_with_item,
            "accepted_without_item": counts.accepted_without_item,
            "created": counts.created,
            **labels,
        }
    )


@router.get(
    "/routines/proposal-counts",
    response_model=GardenProposalCountsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def routine_proposal_counts(
    access: RequestAccess,
    routines: Routines,
    proposals: Proposals,
    projects: ProjectReads,
    project: QueryProject,
    since: Annotated[str, Query()],
    clock: FromDishka[IClock],
    until: Annotated[str | None, Query()] = None,
    routine: Annotated[str | None, Query()] = None,
    origin: Annotated[GardenProposalOrigin | None, Query()] = None,
) -> GardenProposalCountsView:
    """Garden-proposal counts per origin, routine, and class over
    `[since, until)` (`until` defaulting to now), split into open/passed/accepted-with-item/accepted-without-item —
    `created` is their sum. `routine` narrows to one routine's rows of
    both origins when given, looked up in the project `?project=` names, else in the call's project (the tenant's
    only one, else `422 project_required`); 404 on an unknown one. `?project=` alone narrows to that project's
    rows; with neither, the rows of every project the caller views are counted, one row per project. `origin`
    narrows to one origin.
    422 on a malformed instant or `until <= since`."""
    parsed_since = _parse_instant(since, field="since")
    parsed_until = clock.now() if until is None else _parse_instant(until, field="until")
    try:
        require_until_after_since(parsed_since, parsed_until)
    except InvalidWindowError as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_window_invalid_problem, str(exc))) from exc
    project_id: str | None = project
    if routine is not None:
        if project_id is None:
            project_id = project_of_call(projects, access).project_id
        if routines.get_by_slug(project_id, routine) is None:
            raise ProblemHTTPException(
                partial(problems_garden.routine_not_found_problem, f"unknown routine {routine!r}", 404)
            )
    within = listed_projects(access, Permission.FLEET_VIEW, None if project_id is None else ProjectId(project_id))
    rows = [
        row
        for row in proposals.counts_by_class(
            since=parsed_since,
            until=parsed_until,
            routine_name=routine,
            project_id=store_project(within),
            origin=origin,
        )
        if in_projects(within, row.project_id)
    ]
    labels = ProjectLabels.read(projects, (c.project_id for c in rows))
    return GardenProposalCountsView(
        since=iso_utc(parsed_since),
        until=iso_utc(parsed_until),
        routine=routine,
        origin=origin,
        rows=[_proposal_counts_row_view(c, labels.fields(c.project_id)) for c in rows],
    )


@router.get(
    "/routines/{routine_id}",
    response_model=RoutineView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_routine))],
)
@inject_sync
def get_routine(
    routine_id: str, routines: Routines, projects: ProjectReads, urgencies: Urgencies, cadences: Cadences
) -> RoutineView:
    """One routine's whole record; 404 on an unknown id."""
    return _labelled(_routine_or_404(routine_id, routines), projects, urgencies, cadences)


def _baseline_view(baseline: RoutineBaseline) -> RoutineBaselineView:
    return RoutineBaselineView(
        scope_slug=baseline.scope_slug,
        finding_set_id=baseline.finding_set_id,
        recorded_at=iso_utc(baseline.recorded_at),
        repos=[
            RoutineBaselineRepoView(repo=r.repo, revision=r.revision, landed_since=r.landed_since)
            for r in baseline.repos
        ],
    )


@router.get(
    "/routines/{routine_id}/baselines",
    response_model=list[RoutineBaselineView],
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_routine))],
)
@inject_sync
def routine_baselines(routine_id: str, routines: Routines, baselines: Baselines) -> list[RoutineBaselineView]:
    """Every scope `routine_id` has swept; a scope it never swept has no row.
    404 on an unknown routine id."""
    routine = routines.get(routine_id)
    if routine is None:
        raise ProblemHTTPException(
            partial(problems_garden.routine_not_found_problem, f"unknown routine {routine_id}", 404)
        )
    return [_baseline_view(b) for b in baselines.baselines_for(routine)]


@router.get(
    "/routines/{routine_id}/scopes",
    response_model=list[str],
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_routine))],
)
@inject_sync
def list_routine_scopes(routine_id: str, routines: Routines, routine_scopes: RoutineScopes) -> list[str]:
    """Every scope slug linked to `routine_id`, sorted — its own default
    scope is always among them. 404 on an unknown routine id."""
    routine = routines.get(routine_id)
    if routine is None:
        raise ProblemHTTPException(
            partial(problems_garden.routine_not_found_problem, f"unknown routine {routine_id}", 404)
        )
    return routine_scopes.list_scopes(routine.routine_id)


def _resolve_scope_for_membership(routine: Routine, scope_slug: str, scopes: IReadScopeRepository) -> Scope:
    """Parse and resolve `scope_slug` within `routine`'s project for a link/unlink write: 422 on a malformed
    slug, 404 on a well-formed one the project does not hold — a management verb never silently mints
    (`hub scope create` is the one deliberate mint path)."""
    try:
        slug = ScopeSlug.parse(scope_slug)
    except ScopeSlugError as exc:
        raise ProblemHTTPException(partial(problems_garden.scope_slug_invalid_problem, str(exc))) from exc
    scope = scopes.get(routine.project_id, slug.value)
    if scope is None:
        raise ProblemHTTPException(partial(problems_garden.scope_not_found_problem, f"unknown scope {scope_slug}", 404))
    return scope


@router.put("/routines/{routine_id}/scopes/{scope_slug}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
@inject_sync
def link_routine_scope(
    routine_id: str,
    scope_slug: str,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.ROUTINE_EDIT, at=of_routine))],
    door: RequestDoor,
    routines: Routines,
    scopes: Scopes,
    membership: Membership,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> Response:
    """Link `scope_slug` into `routine_id`'s own set — a routine edit of its `scopes`;
    linking a linked scope writes nothing. 404 on an unknown routine id or a well-formed but
    unknown scope slug; 422 on a malformed scope slug; 409 on a stale `If-Match`."""
    routine = _routine_or_404(routine_id, routines)
    scope = _resolve_scope_for_membership(routine, scope_slug, scopes)
    try:
        moved = membership.link(routine, scope, change_context(identity, door), if_match=if_match)
    except RoutineScopeOtherProject as exc:
        raise _definition_refusal(exc) from exc
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    # A routine's scope set is what its cadences' `all` chores fan out over, so the link moves their errands too.
    publish_written(events, routine_id, routine, moved, kind="routine-edited", by=identity.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/routines/{routine_id}/scopes/{scope_slug}", status_code=status.HTTP_204_NO_CONTENT, response_model=None
)
@inject_sync
def unlink_routine_scope(
    routine_id: str,
    scope_slug: str,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.ROUTINE_EDIT, at=of_routine))],
    door: RequestDoor,
    routines: Routines,
    scopes: Scopes,
    membership: Membership,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> Response:
    """Unlink `scope_slug` from `routine_id`'s own set — a routine edit of its `scopes`;
    unlinking an unlinked scope writes nothing. 404 on an unknown routine id or a well-formed
    but unknown scope slug; 422 on a malformed scope slug, or on naming the routine's own
    default scope — always a member of its own set; 409 on a stale `If-Match`."""
    routine = _routine_or_404(routine_id, routines)
    scope = _resolve_scope_for_membership(routine, scope_slug, scopes)
    try:
        moved = membership.unlink(routine, scope, change_context(identity, door), if_match=if_match)
    except (RoutineDefaultScopeUnlinkError, RoutineScopeOtherProject) as exc:
        raise _definition_refusal(exc) from exc
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    # A routine's scope set is what its cadences' `all` chores fan out over, so the link moves their errands too.
    publish_written(events, routine_id, routine, moved, kind="routine-edited", by=identity.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _routine_edit(request: RoutineEditRequest, urgencies: UrgencyReading) -> RoutineEdit:
    """The sparse edit ``request`` states — only its present fields, the default scope slug parsed and the default
    urgency, named by id or slug, resolved to its id."""
    present = {name: getattr(request, name) for name in request.model_fields_set}
    slug = present.get("default_scope_slug")
    if slug is not None:
        present["default_scope_slug"] = ScopeSlug.parse(slug)
    if DEFAULT_URGENCY_FIELD in present:
        urgency = present.pop(DEFAULT_URGENCY_FIELD)
        present["default_urgency_id"] = (
            None if urgency is None else urgencies.named(DEFAULT_URGENCY_FIELD, urgency).urgency_id
        )
    return RoutineEdit(**present)


@router.patch("/routines/{routine_id}", response_model=RoutineView)
@inject_sync
def edit_routine(
    routine_id: str,
    request: RoutineEditRequest,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.ROUTINE_EDIT, at=of_routine))],
    door: RequestDoor,
    routines: Routines,
    authoring: Authoring,
    projects: ProjectReads,
    urgencies: Urgencies,
    cadences: Cadences,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> RoutineView:
    """Apply only the fields present; an explicit `null` clears `default_effort` or `default_urgency`, and a present
    `slug` must restate the current one. A no-op writes nothing. 404 unknown id; 422 on a slug change, a `null` field,
    a malformed default scope slug, a graph name with no enabled mint, or `urgency_unknown`/`urgency_retired`; 409 on
    a stale `If-Match`."""
    routine = _routine_or_404(routine_id, routines)
    try:
        edited = authoring.edit(
            routine, _routine_edit(request, urgencies), change_context(identity, door), if_match=if_match
        )
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    except (
        ScopeSlugError,
        RoutineSlugImmutableError,
        RoutineGraphUnresolvedError,
        RoutineScopeOtherProject,
        InvalidHarnesses,
    ) as exc:
        raise _definition_refusal(exc) from exc
    publish_written(events, routine_id, routine, edited, kind="routine-edited", by=identity.username)
    return _labelled(edited, projects, urgencies, cadences)


@router.post("/routines/{routine_id}/retire", response_model=RoutineView, status_code=status.HTTP_202_ACCEPTED)
@inject_sync
def retire_routine(
    routine_id: str,
    request: RoutineLifecycleRequest,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.ROUTINE_EDIT, at=of_routine))],
    door: RequestDoor,
    routines: Routines,
    lifecycle: Lifecycle,
    projects: ProjectReads,
    urgencies: Urgencies,
    cadences: Cadences,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> RoutineView:
    """Retire a routine — a reversible brake; retiring a retired routine writes nothing.
    404 on an unknown id, 409 on a stale `If-Match`."""
    routine = _routine_or_404(routine_id, routines)
    try:
        retired = lifecycle.retire(routine, change_context(identity, door), by=identity.user_id, if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    publish_written(events, routine_id, routine, retired, kind="routine-retired", by=identity.username)
    return _labelled(retired, projects, urgencies, cadences)


@router.post("/routines/{routine_id}/enable", response_model=RoutineView, status_code=status.HTTP_202_ACCEPTED)
@inject_sync
def enable_routine(
    routine_id: str,
    request: RoutineLifecycleRequest,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.ROUTINE_EDIT, at=of_routine))],
    door: RequestDoor,
    routines: Routines,
    lifecycle: Lifecycle,
    projects: ProjectReads,
    urgencies: Urgencies,
    cadences: Cadences,
    events: Events,
    if_match: Annotated[int | None, Header()] = None,
) -> RoutineView:
    """Re-enable a retired routine; enabling an enabled one writes nothing. 404 on an
    unknown id, 409 on a stale `If-Match`."""
    routine = _routine_or_404(routine_id, routines)
    try:
        enabled = lifecycle.enable(routine, change_context(identity, door), by=identity.user_id, if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _revision_conflict(exc) from exc
    publish_written(events, routine_id, routine, enabled, kind="routine-enabled", by=identity.username)
    return _labelled(enabled, projects, urgencies, cadences)


def _sweeps_view(sweeps: GardenSweeps) -> GardenSweepsView:
    return GardenSweepsView(
        routine_name=sweeps.routine_name,
        since=iso_utc(sweeps.since),
        until=iso_utc(sweeps.until),
        last_swept=[
            ScopeSweepView(
                scope_slug=s.scope_slug,
                finding_set_id=s.finding_set_id,
                produced_at=iso_utc(s.produced_at) if s.produced_at is not None else None,
                revisions=s.revisions,
            )
            for s in sweeps.last_swept
        ],
        measurements=[
            MeasurementReadingView(
                scope_slug=m.scope_slug, produced_at=iso_utc(m.produced_at), measurement=m.measurement
            )
            for m in sweeps.measurements
        ],
    )


@router.get(
    "/routines/{routine_id}/sweeps",
    response_model=GardenSweepsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_routine))],
)
@inject_sync
def routine_sweeps(
    routine_id: str,
    sweeps_service: FromDishka[GardenSweepsService],
    routines: Routines,
    since: Annotated[str, Query()],
    clock: FromDishka[IClock],
    until: Annotated[str | None, Query()] = None,
) -> GardenSweepsView:
    """``routine_id``'s per-scope last-swept table — the routine's declared
    set, retired scopes filtered out unless already swept while linked — and its
    measurement series over ``[since, until)``, ``until`` defaulting to now; the last-swept table is not windowed.
    404 on an unknown id; 422 on a malformed instant or a non-positive span. Positive spans are uncapped for
    historical comparison."""
    routine = routines.get(routine_id)
    if routine is None:
        raise ProblemHTTPException(
            partial(problems_garden.routine_not_found_problem, f"unknown routine {routine_id}", 404)
        )
    parsed_since = _parse_instant(since, field="since")
    parsed_until = clock.now() if until is None else _parse_instant(until, field="until")
    try:
        window = SweepWindow.of(parsed_since, parsed_until)
    except InvalidWindowError as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_window_invalid_problem, str(exc))) from exc
    sweeps = sweeps_service.sweeps(routine, since=window.since, until=window.until)
    return _sweeps_view(sweeps)


def _run_response(result: RunResult) -> RoutineRunResponse:
    baseline = result.baseline
    return RoutineRunResponse(
        chunk_id=result.chunk_id,
        source=result.item.source,
        ref=result.item.ref,
        title=result.item.title,
        body=result.item.body,
        routine_name=result.item.routine_name or "",
        scope_slug=result.item.scope_slug or "",
        effective_mode=result.effective_mode,
        downgraded=result.downgraded,
        baseline_finding_set_id=baseline.finding_set_id if baseline is not None else None,
        baseline_revisions=dict(baseline.revisions) if baseline is not None else None,
        created_at=iso_utc(result.item.created_at),
    )


@router.post(
    "/routines/{routine_id}/run",
    response_model=RoutineRunResponse,
    status_code=status.HTTP_201_CREATED,
)
@inject_sync
def run_routine(
    routine_id: str,
    request: RoutineRunRequest,
    runs: FromDishka[RunService],
    urgencies: Urgencies,
    work_sources: FromDishka[IWorkSourceRegistry],
    frames: FromDishka[ChunkFrameLoader],
    events: FromDishka[EventBroker],
    routines: Routines,
    scopes: Scopes,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_routine))],
) -> object:
    """Mint and ingest a hub work item from the routine; its chunk rests ``not_ready`` until promoted. 422 on an
    unknown ``mode`` (before any lookup), a malformed, unheld, or unrelated scope, or ``urgency_unknown``/
    ``urgency_retired`` (a stated urgency outranks the routine's default for this run); 404 unknown id; 503 on a
    retired routine (before the scope is parsed), a retired scope, or a graph with no enabled mint; 409 on an
    out-of-band ingest holding the allocated pointer."""
    routine = routines.get(routine_id)
    if routine is None:
        raise ProblemHTTPException(
            partial(problems_garden.routine_not_found_problem, f"unknown routine {routine_id}", 404)
        )
    try:
        runs.refuse_if_retired(routine)
    except RoutineRetiredError as exc:
        raise ProblemHTTPException(partial(problems_garden.routine_not_runnable_problem, str(exc))) from exc
    urgency = stated_urgency(request.urgency, urgencies)
    try:
        slug = routine.effective_scope_slug(
            ScopeSlug.parse(request.scope_slug) if request.scope_slug is not None else None
        )
    except ScopeSlugError as exc:
        raise ProblemHTTPException(partial(problems_garden.scope_slug_invalid_problem, str(exc))) from exc
    scope = scopes.get(routine.project_id, slug.value)
    if scope is None:
        raise ProblemHTTPException(
            partial(problems_garden.scope_not_found_problem, f"unknown scope {slug.value!r}", 422)
        )
    try:
        result = runs.run(
            routine,
            scope=scope,
            mode=request.mode,
            note=request.note,
            author=WorkItemAuthor.user(identity.user_id),
            urgency=urgency,
        )
    except (UrgencyUnknown, UrgencyRetired) as exc:  # retired after the edge's check
        raise urgency_refusal(exc) from exc
    except ScopeNotRelatedError as exc:
        raise ProblemHTTPException(
            partial(
                problems_garden.routine_scope_not_related_problem,
                f"scope {exc.slug!r} is not related to routine {exc.routine_id!r} — link it first with "
                f"`winter hub routine scope add {exc.routine_id} {exc.slug} --tenant <tenant_id>`",
            )
        ) from exc
    except (RoutineGraphUnresolvedError, ScopeRetiredError, RoutineRetiredError) as exc:
        raise ProblemHTTPException(partial(problems_garden.routine_not_runnable_problem, str(exc))) from exc
    except IngestConflict as exc:
        raise ingest_conflict_refusal(work_sources, exc) from exc
    # The chunk is minted `not_ready`, so its post-write status reads `not_ready`.
    chunk_events.ChunkChanged.of(frames, result.chunk_id, prev_status=None).publish(
        cause="minted", key=f"chunks:{result.chunk_id}"
    )
    events.publish_queue_changed([routine.project_id])  # the mint adds the chunk to the backlog list
    return _run_response(result)
