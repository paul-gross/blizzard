"""Garden-proposal routes — the read routes render a proposal's closure
once one exists; the two closing writes are their own POST routes, both
human-plane and gated on `Permission.GARDEN_TRIAGE`, as is every authoring write and a finding's settlement."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.garden_proposals import GardenProposalOrigin
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import chunk_events, problems, problems_admin, problems_garden
from winter_fleet.hub.api.access import (
    Access,
    Located,
    RequestAccess,
    anywhere,
    each_of,
    gate,
    project_path,
    the_calls_project,
)
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.chunk_views import ingest_conflict_refusal
from winter_fleet.hub.api.locators import (
    finding_located,
    in_projects,
    listed_projects,
    of_finding,
    of_proposal,
    proposal_located,
    store_project,
)
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_label_fields import ProjectLabelFields
from winter_fleet.hub.api.project_labels import ProjectLabels
from winter_fleet.hub.api.project_params import PathProject, QueryProject, project_of_call
from winter_fleet.hub.api.urgencies import resolved_urgency, urgency_refusal
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import AllProjects
from winter_fleet.hub.auth.reach import Project as ProjectArea
from winter_fleet.hub.domain.chunk.ingest import IngestConflict
from winter_fleet.hub.domain.garden.findings.model import Finding, IReadFindingRepository
from winter_fleet.hub.domain.garden.proposals.closure import (
    GardenProposalClosure,
    GardenProposalClosureService,
    GardenProposalMintFieldWithoutMint,
    GardenProposalPassReasonRequired,
    IReadGardenProposalClosureRepository,
)
from winter_fleet.hub.domain.garden.proposals.model import (
    DuplicateProposalFindingError,
    GardenProposal,
    GardenProposalAlreadyClosed,
    GardenProposalAuthoring,
    GardenProposalBlankFieldError,
    GardenProposalEdit,
    GardenProposalEmptyEditError,
    GardenProposalFindingAlreadyLinkedError,
    GardenProposalFindingExitedError,
    GardenProposalFindingNotLinkedError,
    GardenProposalFindingOtherProjectError,
    GardenProposalNoFindingsError,
    GardenProposalRoutineOtherProjectError,
    GardenProposalVerb,
    IReadGardenProposalRepository,
)
from winter_fleet.hub.domain.garden.proposals.resolution import resolve_proposal_findings
from winter_fleet.hub.domain.garden.routines import IReadRoutineRepository
from winter_fleet.hub.domain.graph.authoring import DefaultGraphRetired
from winter_fleet.hub.domain.kernel.pagination import DEFAULT_LIMIT, MAX_LIMIT, MalformedCursor
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId
from winter_fleet.hub.domain.urgency.model import UrgencyRetired, UrgencyUnknown
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.domain.work_items.model import WorkItemFieldBlank
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry
from winter_fleet.wire.garden_proposal import (
    GardenProposalAcceptRequest,
    GardenProposalAcceptResponse,
    GardenProposalClosureView,
    GardenProposalCreateRequest,
    GardenProposalEditRequest,
    GardenProposalFindingsRequest,
    GardenProposalPassRequest,
    GardenProposalsPageView,
    GardenProposalView,
)

_GUARDS = [Depends(reject_runner_principal), Depends(tenant_bound)]
router = APIRouter(prefix="/api", tags=["garden-proposals"], dependencies=_GUARDS)
project_router = APIRouter(prefix="/api/projects/{project}", tags=["garden-proposals"], dependencies=_GUARDS)
Proposals = FromDishka[IReadGardenProposalRepository]
Closures = FromDishka[IReadGardenProposalClosureRepository]
Closing = FromDishka[GardenProposalClosureService]
Authoring = FromDishka[GardenProposalAuthoring]
Findings = FromDishka[IReadFindingRepository]
Routines = FromDishka[IReadRoutineRepository]
ProjectReads = FromDishka[IReadProjectRepository]
Sources = FromDishka[IWorkSourceRegistry]
Frames = FromDishka[ChunkFrameLoader]
Events = FromDishka[EventBroker]
Urgencies = FromDishka[UrgencyReading]
_VIEW_ONE = Depends(gate(Permission.FLEET_VIEW, at=of_proposal))
_TRIAGE_ONE = Depends(gate(Permission.GARDEN_TRIAGE, at=of_proposal))
_TRIAGE_FINDINGS = Depends(gate(Permission.GARDEN_TRIAGE, at=each_of(of_finding)))


def closure_view(closure: GardenProposalClosure) -> GardenProposalClosureView:
    return GardenProposalClosureView(
        closure=closure.closure,
        reason=closure.reason,
        closed_by=closure.closed_by,
        closed_at=iso_utc(closure.closed_at),
        item_outcome=closure.item_outcome,
        source=closure.source,
        ref=closure.ref,
    )


def garden_proposal_view(
    proposal: GardenProposal, closure: GardenProposalClosure | None, labels: ProjectLabelFields | None = None
) -> GardenProposalView:
    """The one ``GardenProposal`` -> ``GardenProposalView`` projection, labelled with its project when ``labels``
    is given — the ``finding_view`` shape."""
    return GardenProposalView.model_validate(
        {
            "proposal_id": proposal.proposal_id,
            "origin": proposal.origin,
            "routine_name": proposal.routine_name,
            "created_by": proposal.created_by,
            "class": proposal.class_,
            "title": proposal.title,
            "body": proposal.body,
            "findings": list(proposal.findings),
            "created_at": iso_utc(proposal.created_at),
            "closure": closure_view(closure) if closure is not None else None,
            **(labels if labels is not None else {}),
        }
    )


def _labelled(
    proposal: GardenProposal, closure: GardenProposalClosure | None, projects: IReadProjectRepository
) -> GardenProposalView:
    """``proposal``'s view, labelled from one read of its project."""
    labels = ProjectLabels.read(projects, [proposal.project_id]).fields(proposal.project_id)
    return garden_proposal_view(proposal, closure, labels)


def _get_or_404(proposal_id: str, proposals: IReadGardenProposalRepository) -> GardenProposal:
    proposal = proposals.get(proposal_id)
    if proposal is None:
        raise ProblemHTTPException(
            partial(problems_garden.garden_proposal_not_found_problem, f"unknown garden proposal {proposal_id}")
        )
    return proposal


def _require_open_for(
    verb: GardenProposalVerb, proposal: GardenProposal, closures: IReadGardenProposalClosureRepository
) -> None:
    """409 when `verb` is refused as closed — checked before any finding id is resolved,
    since a closed proposal refuses every verb as closed ahead of any other refusal."""
    try:
        proposal.require_legal(verb, closures.get(proposal.proposal_id))
    except GardenProposalAlreadyClosed as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_already_closed_problem, str(exc))) from exc


def _resolve_findings_or_422(finding_ids: list[str], findings: IReadFindingRepository) -> list[Finding]:
    """`IReadFindingRepository.get_many` resolved against `finding_ids`, preserving the
    caller's order; 422s naming every id `get_many` dropped — the whole
    call is refused, not the unknown ones alone."""
    found = findings.get_many(finding_ids)
    missing = sorted({fid for fid in finding_ids if fid not in found})
    if missing:
        raise ProblemHTTPException(
            partial(problems_garden.garden_proposal_invalid_problem, f"unknown finding id(s): {', '.join(missing)}")
        )
    return [found[fid] for fid in finding_ids]


def _require_linkable(access: Access, findings: IReadFindingRepository, finding_ids: list[str]) -> None:
    """``garden:triage`` where every finding a body names lives, before anything changes; one the caller cannot see
    is refused as an unknown finding id."""
    located = finding_located(findings, finding_ids)
    access.require_each(
        Permission.GARDEN_TRIAGE,
        [
            None
            if one is None
            else Located(
                one.project_id,
                partial(problems_garden.garden_proposal_invalid_problem, f"unknown finding id(s): {finding_id}"),
            )
            for finding_id, one in zip(finding_ids, located, strict=True)
        ],
    )


def _page(
    proposals: IReadGardenProposalRepository,
    closures: IReadGardenProposalClosureRepository,
    projects: IReadProjectRepository,
    within: AllProjects | frozenset[ProjectId],
    *,
    cursor: str | None,
    limit: int,
    origin: GardenProposalOrigin | None,
) -> GardenProposalsPageView:
    try:
        page = proposals.list_page(cursor=cursor, limit=limit, origin=origin, project_id=store_project(within))
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    # Several projects have no store filter: the page is narrowed after the read, so it may come back short.
    shown = [p for p in page.proposals if in_projects(within, p.project_id)]
    held = closures.get_many([p.proposal_id for p in shown])
    labels = ProjectLabels.read(projects, (p.project_id for p in shown))
    return GardenProposalsPageView(
        proposals=[garden_proposal_view(p, held.get(p.proposal_id), labels.fields(p.project_id)) for p in shown],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/garden-proposals",
    response_model=GardenProposalsPageView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def list_garden_proposals(
    access: RequestAccess,
    proposals: Proposals,
    closures: Closures,
    projects: ProjectReads,
    project: QueryProject,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    origin: Annotated[GardenProposalOrigin | None, Query()] = None,
) -> GardenProposalsPageView:
    """Every garden proposal, newest first, bounded and keyset-paginated — of the project `?project=` names, else
    of every project the caller views. `origin` narrows to `routine-run` or `operator` proposals."""
    within = listed_projects(access, Permission.FLEET_VIEW, project)
    return _page(proposals, closures, projects, within, cursor=cursor, limit=limit, origin=origin)


@project_router.get(
    "/garden-proposals",
    response_model=GardenProposalsPageView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=project_path))],
)
@inject_sync
def list_project_garden_proposals(
    proposals: Proposals,
    closures: Closures,
    projects: ProjectReads,
    project: PathProject,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    origin: Annotated[GardenProposalOrigin | None, Query()] = None,
) -> GardenProposalsPageView:
    """The project's garden proposals, newest first, bounded and keyset-paginated; `origin` narrows to one
    origin. 404 on an unknown project."""
    return _page(
        proposals, closures, projects, frozenset({project.project_id}), cursor=cursor, limit=limit, origin=origin
    )


@router.get(
    "/garden-proposals/{proposal_id}",
    response_model=GardenProposalView,
    dependencies=[_VIEW_ONE],
)
@inject_sync
def get_garden_proposal(
    proposal_id: str, proposals: Proposals, closures: Closures, projects: ProjectReads
) -> GardenProposalView:
    """One garden proposal's whole record; 404 on an unknown id."""
    proposal = _get_or_404(proposal_id, proposals)
    return _labelled(proposal, closures.get(proposal_id), projects)


@router.post("/garden-proposals/{proposal_id}/pass", response_model=GardenProposalView)
@inject_sync
def pass_garden_proposal(
    proposal_id: str,
    request: GardenProposalPassRequest,
    proposals: Proposals,
    closing: Closing,
    projects: ProjectReads,
    events: Events,
    identity: Annotated[ResolvedIdentity, _TRIAGE_ONE],
) -> GardenProposalView:
    """Pass the proposal at `{proposal_id}`, recording the given reason. Passing is not a
    dismissal — it is the note that stops a later run raising the same response as
    though it were new. 404 for an unknown proposal, 409 when the proposal already
    carries a closure — closure is terminal, so it wins over every other refusal — and
    422 for a blank reason."""
    proposal = _get_or_404(proposal_id, proposals)
    try:
        closure = closing.pass_(proposal, reason=request.reason, by=identity.user_id)
    except GardenProposalPassReasonRequired as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_invalid_problem, str(exc))) from exc
    except GardenProposalAlreadyClosed as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_already_closed_problem, str(exc))) from exc
    events.publish_garden_changed(
        proposal_id, kind="proposal-passed", project_id=proposal.project_id, by=identity.username
    )
    return _labelled(proposal, closure, projects)


@router.post("/garden-proposals/{proposal_id}/accept", response_model=GardenProposalAcceptResponse)
@inject_sync
def accept_garden_proposal(
    proposal_id: str,
    request: GardenProposalAcceptRequest,
    proposals: Proposals,
    closing: Closing,
    findings: Findings,
    sources: Sources,
    frames: Frames,
    events: Events,
    projects: ProjectReads,
    urgencies: Urgencies,
    identity: Annotated[ResolvedIdentity, _TRIAGE_ONE],
) -> object:
    """Accept the proposal. `mint_work_item` mints a linked hub item from `body` (or the proposal's own), wrapped in
    the "Related findings" template when it names findings; false records the decline. Promotes nothing; a blank
    reason is stored as none. A closed proposal is refused 409 first, whatever the request states. 404 unknown; 422
    `body` or `urgency` without a mint, a minting accept's `urgency_unknown`/`urgency_retired`, or a blank minted title
    or body; 409 closed or a raced ingest; 503 the default graph retired."""
    proposal = _get_or_404(proposal_id, proposals)
    proposal_findings = resolve_proposal_findings(findings, proposal.findings)
    try:
        accepted = closing.accept(
            proposal,
            reason=request.reason,
            by=identity.user_id,
            body=request.body,
            mint=request.mint_work_item,
            findings=proposal_findings,
            urgency=resolved_urgency(request.urgency, urgencies),
        )
    except (UrgencyUnknown, UrgencyRetired) as exc:
        raise urgency_refusal(exc) from exc
    except (GardenProposalMintFieldWithoutMint, WorkItemFieldBlank) as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_invalid_problem, str(exc))) from exc
    except GardenProposalAlreadyClosed as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_already_closed_problem, str(exc))) from exc
    except DefaultGraphRetired as exc:
        raise ProblemHTTPException(partial(problems_admin.default_graph_retired_problem, str(exc))) from exc
    except IngestConflict as exc:
        raise ingest_conflict_refusal(sources, exc) from exc
    events.publish_garden_changed(
        proposal_id, kind="proposal-accepted", project_id=proposal.project_id, by=identity.username
    )
    if accepted.chunk_id is not None:
        # A freshly minted chunk rests `not_ready`, exactly as a `POST
        # /work-sources/hub/items` mint does.
        chunk_events.ChunkChanged.of(frames, accepted.chunk_id, prev_status=None).publish(
            cause="minted", key=f"chunks:{accepted.chunk_id}"
        )
        events.publish_queue_changed([proposal.project_id])  # mint adds the chunk to the backlog list
    return GardenProposalAcceptResponse(
        **_labelled(proposal, accepted.closure, projects).model_dump(), chunk_id=accepted.chunk_id
    )


def _create(
    request: GardenProposalCreateRequest,
    routines: IReadRoutineRepository,
    findings: IReadFindingRepository,
    authoring: GardenProposalAuthoring,
    access: Access,
    project: Project,
    events: EventBroker,
) -> GardenProposalView:
    identity = access.identity
    routine = None
    if request.routine is not None:
        routine = routines.get_by_slug(project.project_id, request.routine)
        if routine is None:
            raise ProblemHTTPException(
                partial(problems_garden.routine_not_found_problem, f"unknown routine {request.routine!r}", 422)
            )
    _require_linkable(access, findings, request.findings)
    linked = _resolve_findings_or_422(request.findings, findings)
    try:
        proposal = authoring.create_operator(
            project=project,
            created_by=identity.user_id,
            routine=routine,
            class_=request.class_,
            title=request.title,
            body=request.body,
            findings=linked,
        )
    except (
        DuplicateProposalFindingError,
        GardenProposalFindingExitedError,
        GardenProposalFindingOtherProjectError,
        GardenProposalRoutineOtherProjectError,
        GardenProposalBlankFieldError,
    ) as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_invalid_problem, str(exc))) from exc
    events.publish_garden_changed(
        proposal.proposal_id, kind="proposal-filed", project_id=proposal.project_id, by=identity.username
    )
    return garden_proposal_view(proposal, None, ProjectLabels.of_project(project).fields(proposal.project_id))


@router.post(
    "/garden-proposals",
    response_model=GardenProposalView,
    status_code=status.HTTP_201_CREATED,
    deprecated=True,
    dependencies=[Depends(gate(Permission.GARDEN_TRIAGE, at=the_calls_project))],
)
@inject_sync
def create_garden_proposal(
    request: GardenProposalCreateRequest,
    routines: Routines,
    findings: Findings,
    authoring: Authoring,
    projects: ProjectReads,
    events: Events,
    access: RequestAccess,
) -> GardenProposalView:
    """Mint an operator-authored proposal in the call's project (the tenant's only one, else `422
    project_required`), naming `routine` when the caller names one, else none. 422 for a blank title/class/body,
    an unknown routine, or an unknown, exited, or duplicate finding id, or one of another project — the whole
    call is refused, nothing is linked. Deprecated: `POST /api/projects/{project}/garden-proposals`."""
    project = project_of_call(projects, access)
    access.require(Permission.GARDEN_TRIAGE, ProjectArea(project.project_id))
    return _create(request, routines, findings, authoring, access, project, events)


@project_router.post(
    "/garden-proposals",
    response_model=GardenProposalView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(gate(Permission.GARDEN_TRIAGE, at=project_path))],
)
@inject_sync
def create_project_garden_proposal(
    request: GardenProposalCreateRequest,
    routines: Routines,
    findings: Findings,
    authoring: Authoring,
    access: RequestAccess,
    project: PathProject,
    events: Events,
) -> GardenProposalView:
    """Mint an operator-authored proposal in the project, naming `routine` — one of the project's — when the
    caller names one, else none. 422 for a blank title/class/body, an unknown routine, or an unknown, exited, or
    duplicate finding id, or one of another project — the whole call is refused, nothing is linked. 404 on an
    unknown project."""
    return _create(request, routines, findings, authoring, access, project, events)


@router.patch(
    "/garden-proposals/{proposal_id}",
    response_model=GardenProposalView,
)
@inject_sync
def edit_garden_proposal(
    proposal_id: str,
    request: GardenProposalEditRequest,
    proposals: Proposals,
    closures: Closures,
    authoring: Authoring,
    projects: ProjectReads,
    events: Events,
    identity: Annotated[ResolvedIdentity, _TRIAGE_ONE],
) -> GardenProposalView:
    """Replace the given fields of `{proposal_id}` in place, all-or-nothing
    — works on either origin while open. 404 unknown proposal, 409 already closed,
    422 a blank title/class/body or an edit naming no field."""
    proposal = _get_or_404(proposal_id, proposals)
    edit = GardenProposalEdit(
        title=request.title if request.title is not None else UNSET,
        class_=request.class_ if request.class_ is not None else UNSET,
        body=request.body if request.body is not None else UNSET,
    )
    try:
        updated = authoring.edit(proposal, edit)
    except (GardenProposalBlankFieldError, GardenProposalEmptyEditError) as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_invalid_problem, str(exc))) from exc
    except GardenProposalAlreadyClosed as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_already_closed_problem, str(exc))) from exc
    events.publish_garden_changed(
        proposal_id, kind="proposal-edited", project_id=updated.project_id, by=identity.username
    )
    return _labelled(updated, closures.get(proposal_id), projects)


@router.post(
    "/garden-proposals/{proposal_id}/attach",
    response_model=GardenProposalView,
)
@inject_sync
def attach_garden_proposal_findings(
    proposal_id: str,
    request: GardenProposalFindingsRequest,
    proposals: Proposals,
    closures: Closures,
    findings: Findings,
    authoring: Authoring,
    projects: ProjectReads,
    events: Events,
    identity: Annotated[ResolvedIdentity, _TRIAGE_FINDINGS],
    access: RequestAccess,
) -> GardenProposalView:
    """Link the given finding ids to `{proposal_id}` — works on either origin
    while open. 404 unknown proposal, 409 already closed, 422 no finding id, an unknown,
    exited, or duplicate finding id, one of another project than the proposal's, or one
    already linked to this proposal — the whole call is refused, nothing is linked."""
    access.require_located(Permission.GARDEN_TRIAGE, proposal_located(proposals, proposal_id))
    proposal = _get_or_404(proposal_id, proposals)
    _require_open_for(GardenProposalVerb.ATTACH, proposal, closures)
    _require_linkable(access, findings, request.findings)
    linked = _resolve_findings_or_422(request.findings, findings)
    try:
        updated = authoring.attach(proposal, linked)
    except (
        GardenProposalNoFindingsError,
        DuplicateProposalFindingError,
        GardenProposalFindingExitedError,
        GardenProposalFindingOtherProjectError,
        GardenProposalFindingAlreadyLinkedError,
    ) as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_invalid_problem, str(exc))) from exc
    except GardenProposalAlreadyClosed as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_already_closed_problem, str(exc))) from exc
    events.publish_garden_changed(
        proposal_id, kind="proposal-edited", project_id=updated.project_id, by=identity.username
    )
    return _labelled(updated, closures.get(proposal_id), projects)


@router.post(
    "/garden-proposals/{proposal_id}/detach",
    response_model=GardenProposalView,
)
@inject_sync
def detach_garden_proposal_findings(
    proposal_id: str,
    request: GardenProposalFindingsRequest,
    proposals: Proposals,
    closures: Closures,
    findings: Findings,
    authoring: Authoring,
    projects: ProjectReads,
    events: Events,
    identity: Annotated[ResolvedIdentity, _TRIAGE_FINDINGS],
    access: RequestAccess,
) -> GardenProposalView:
    """Unlink the given finding ids from `{proposal_id}` — works on either
    origin while open. 404 unknown proposal, 409 already closed, 422 no finding id, an
    unknown or duplicate id, or one not linked to this proposal."""
    access.require_located(Permission.GARDEN_TRIAGE, proposal_located(proposals, proposal_id))
    proposal = _get_or_404(proposal_id, proposals)
    _require_open_for(GardenProposalVerb.DETACH, proposal, closures)
    _require_linkable(access, findings, request.findings)
    linked = _resolve_findings_or_422(request.findings, findings)
    try:
        updated = authoring.detach(proposal, linked)
    except (GardenProposalNoFindingsError, DuplicateProposalFindingError, GardenProposalFindingNotLinkedError) as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_invalid_problem, str(exc))) from exc
    except GardenProposalAlreadyClosed as exc:
        raise ProblemHTTPException(partial(problems_garden.garden_proposal_already_closed_problem, str(exc))) from exc
    events.publish_garden_changed(
        proposal_id, kind="proposal-edited", project_id=updated.project_id, by=identity.username
    )
    return _labelled(updated, closures.get(proposal_id), projects)
