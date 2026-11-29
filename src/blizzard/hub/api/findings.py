"""Finding routes.

``GET /api/findings`` is the pass's own bucket read
(blizzard-product:/delivered/garden/machinery.md §Managing findings and proposals):
`routine` and `scope` are each independently optional, an absent one meaning "every one,
not filtered on that dimension". The `POST /api/findings/{verb}` routes are the
human-driven exit verbs and `reopen`, delegating to `FindingExitService`."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from blizzard.auth_core import Permission
from blizzard.foundation.findings import FindingFactKind, FindingState
from blizzard.foundation.instants import iso_utc
from blizzard.hub.api import problems, problems_chunks
from blizzard.hub.api.auth import reject_runner_principal
from blizzard.hub.api.auth_session import require, tenant_bound
from blizzard.hub.api.problem_exceptions import ProblemHTTPException
from blizzard.hub.api.project_label_fields import ProjectLabelFields
from blizzard.hub.api.project_labels import ProjectLabels
from blizzard.hub.api.project_params import PathProject, QueryProject, project_of_call
from blizzard.hub.auth.models import ResolvedIdentity
from blizzard.hub.domain.garden.findings.model import (
    AbsorberNotLive,
    DuplicateFindingError,
    Finding,
    FindingExitService,
    FindingFact,
    FindingNoteRequiredError,
    FindingSupersedesItself,
    FindingTransitionRefused,
    FindingWriteContended,
    IReadFindingRepository,
    finding_exit,
)
from blizzard.hub.domain.kernel.pagination import DEFAULT_LIMIT, MAX_LIMIT, MalformedCursor
from blizzard.hub.domain.projects.model import IReadProjectRepository
from blizzard.wire.finding import (
    FindingDetailView,
    FindingExitRequest,
    FindingFactView,
    FindingsPageView,
    FindingSupersedeRequest,
    FindingView,
)

_GUARDS = [Depends(reject_runner_principal), Depends(tenant_bound)]
router = APIRouter(prefix="/api", tags=["findings"], dependencies=_GUARDS)
#: The tenant's finding reads, its exit verbs and its project reads, each resolved through the request's scope.
Findings = FromDishka[IReadFindingRepository]
Exits = FromDishka[FindingExitService]
Projects = FromDishka[IReadProjectRepository]
project_router = APIRouter(prefix="/api/projects/{project}", tags=["findings"], dependencies=_GUARDS)


def _finding_view_fields(finding: Finding, labels: ProjectLabelFields | None = None) -> dict[str, object]:
    """The one `Finding` -> wire-dict projection — `finding_view` wraps it in
    `FindingView.model_validate`, `get_finding` extends it with `facts` and wraps in
    `FindingDetailView.model_validate`, so neither round-trips the other's already-
    validated model through `model_dump`."""
    return {
        "finding_id": finding.finding_id,
        "routine_name": finding.routine_name,
        "scope_slug": finding.scope_slug,
        "class": finding.class_,
        "locus": finding.locus,
        "summary": finding.summary,
        "introduced": finding.introduced,
        "introduced_at": iso_utc(finding.introduced_at) if finding.introduced_at is not None else None,
        "first_observed_at": (iso_utc(finding.first_observed_at) if finding.first_observed_at is not None else None),
        "live": finding.live,
        "state": finding.state,
        "note": finding.note,
        "last_seen_at": iso_utc(finding.last_seen_at) if finding.last_seen_at is not None else None,
        "observed_count": finding.observed_count,
        "source": finding.source,
        "severity": finding.severity,
        "raised_by_chunk_id": finding.raised_by_chunk_id,
        "exit": finding_exit(finding.state),
        **(labels if labels is not None else {}),
    }


def finding_view(finding: Finding, labels: ProjectLabelFields | None = None) -> FindingView:
    """The one ``Finding`` -> ``FindingView`` projection, labelled with its project when ``labels`` is given."""
    return FindingView.model_validate(_finding_view_fields(finding, labels))


def _fact_view(fact: FindingFact) -> FindingFactView:
    """The one ``FindingFact`` -> ``FindingFactView`` projection, `finding_view`'s own
    sibling for a chain entry."""
    return FindingFactView(
        kind=FindingFactKind(fact.kind),
        recorded_at=iso_utc(fact.recorded_at),
        note=fact.note,
        actor=fact.actor,
        proposal_id=fact.proposal_id,
        superseded_by=fact.superseded_by,
    )


def _load_or_404(finding_ids: list[str], findings_repo: IReadFindingRepository) -> list[Finding]:
    """`finding_ids`, in order — one batched read (`get_many`), not one query per id."""
    by_id = findings_repo.get_many(finding_ids)
    findings: list[Finding] = []
    for finding_id in finding_ids:
        finding = by_id.get(finding_id)
        if finding is None:
            raise ProblemHTTPException(
                partial(problems_chunks.finding_not_found_problem, f"unknown finding {finding_id}")
            )
        findings.append(finding)
    return findings


def _reread(
    findings: list[Finding], findings_repo: IReadFindingRepository, projects: IReadProjectRepository
) -> list[FindingView]:
    """Every named finding, re-read post-write, so the response carries the fresh state
    and note an exit verb just recorded rather than the stale pre-call snapshot — one
    batched read (`get_many`), not one query per finding."""
    by_id = findings_repo.get_many([f.finding_id for f in findings])
    labels = ProjectLabels.read(projects, (f.project_id for f in findings))
    views: list[FindingView] = []
    for f in findings:
        fresh = by_id.get(f.finding_id)
        assert fresh is not None  # just written a fact against it; cannot have vanished
        views.append(finding_view(fresh, labels.fields(fresh.project_id)))
    return views


def _page(
    findings: IReadFindingRepository,
    projects: IReadProjectRepository,
    project_id: str | None,
    *,
    routine: str | None,
    scope: str | None,
    source: str | None,
    class_: str | None,
    state: FindingState | None,
    include_gone: bool,
    descending: bool,
    cursor: str | None,
    limit: int,
) -> FindingsPageView:
    try:
        page = findings.list_page(
            project_id=project_id,
            routine_name=routine,
            scope_slug=scope,
            source=source,
            class_=class_,
            state=state,
            include_gone=include_gone,
            descending=descending,
            cursor=cursor,
            limit=limit,
        )
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    labels = ProjectLabels.read(projects, (f.project_id for f in page.findings))
    return FindingsPageView(
        findings=[finding_view(f, labels.fields(f.project_id)) for f in page.findings], next_cursor=page.next_cursor
    )


@router.get("/findings", response_model=FindingsPageView, dependencies=[Depends(require(Permission.FLEET_VIEW))])
@inject_sync
def list_findings(
    findings: Findings,
    projects: Projects,
    project: QueryProject,
    routine: Annotated[str | None, Query()] = None,
    scope: Annotated[str | None, Query()] = None,
    source: Annotated[str | None, Query()] = None,
    class_: Annotated[str | None, Query(alias="class")] = None,
    state: Annotated[FindingState | None, Query()] = None,
    include_gone: Annotated[bool, Query()] = False,
    descending: Annotated[bool, Query()] = False,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> FindingsPageView:
    """Keyset page across optional routine, scope, source, class and derived state.
    An explicit state overrides `include_gone`; descending cursors walk older IDs.
    A named routine/scope without `?project=` resolves the call's project;
    absent routine, scope and project read the whole tenant."""
    project_id: str | None = project
    if project_id is None and (routine is not None or scope is not None):
        project_id = project_of_call(projects).project_id
    return _page(
        findings,
        projects,
        project_id,
        routine=routine,
        scope=scope,
        source=source,
        class_=class_,
        state=state,
        include_gone=include_gone,
        descending=descending,
        cursor=cursor,
        limit=limit,
    )


@project_router.get(
    "/findings", response_model=FindingsPageView, dependencies=[Depends(require(Permission.FLEET_VIEW))]
)
@inject_sync
def list_project_findings(
    findings: Findings,
    projects: Projects,
    project: PathProject,
    routine: Annotated[str | None, Query()] = None,
    scope: Annotated[str | None, Query()] = None,
    source: Annotated[str | None, Query()] = None,
    class_: Annotated[str | None, Query(alias="class")] = None,
    state: Annotated[FindingState | None, Query()] = None,
    include_gone: Annotated[bool, Query()] = False,
    descending: Annotated[bool, Query()] = False,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> FindingsPageView:
    """The project's findings bucket, bounded and keyset-paginated, narrowed as `GET /api/findings` narrows by
    `routine`, `scope`, `source`, `class`, `state`, `descending` and `include_gone`; 404 on an unknown project."""
    return _page(
        findings,
        projects,
        project.project_id,
        routine=routine,
        scope=scope,
        source=source,
        class_=class_,
        state=state,
        include_gone=include_gone,
        descending=descending,
        cursor=cursor,
        limit=limit,
    )


def _classes(
    findings: IReadFindingRepository, project_id: str | None, routine: str | None, scope: str | None
) -> list[str]:
    # The list page's ids cannot bound class options: an unloaded page may introduce a new class.
    return findings.distinct_classes(project_id=project_id, routine_name=routine, scope_slug=scope)


@router.get("/findings/classes", response_model=list[str], dependencies=[Depends(require(Permission.FLEET_VIEW))])
@inject_sync
def list_finding_classes(
    findings: Findings,
    projects: Projects,
    project: QueryProject,
    routine: Annotated[str | None, Query()] = None,
    scope: Annotated[str | None, Query()] = None,
) -> list[str]:
    """Distinct class labels for the entire routine/scope bucket, independent of list filters."""
    project_id: str | None = project
    if project_id is None and (routine is not None or scope is not None):
        project_id = project_of_call(projects).project_id
    return _classes(findings, project_id, routine, scope)


@project_router.get(
    "/findings/classes", response_model=list[str], dependencies=[Depends(require(Permission.FLEET_VIEW))]
)
@inject_sync
def list_project_finding_classes(
    findings: Findings,
    project: PathProject,
    routine: Annotated[str | None, Query()] = None,
    scope: Annotated[str | None, Query()] = None,
) -> list[str]:
    """Distinct class labels in this project's routine/scope bucket."""
    return _classes(findings, project.project_id, routine, scope)


@router.get(
    "/findings/{finding_id}", response_model=FindingDetailView, dependencies=[Depends(require(Permission.FLEET_VIEW))]
)
@inject_sync
def get_finding(finding_id: str, findings: Findings, projects: Projects) -> FindingDetailView:
    """One finding's whole record, plus its whole fact chain oldest-first;
    404 on an unknown id."""
    result = findings.get_with_facts(finding_id)
    if result is None:
        raise ProblemHTTPException(partial(problems_chunks.finding_not_found_problem, f"unknown finding {finding_id}"))
    finding, facts = result
    labels = ProjectLabels.read(projects, [finding.project_id]).fields(finding.project_id)
    return FindingDetailView.model_validate(
        {**_finding_view_fields(finding, labels), "facts": [_fact_view(f) for f in facts]}
    )


def _exit_verb(
    request: FindingExitRequest,
    findings_repo: IReadFindingRepository,
    exits: FindingExitService,
    projects: IReadProjectRepository,
    identity: ResolvedIdentity,
    verb: Callable[..., None],
) -> list[FindingView]:
    """The shape every single-note exit verb shares: load or 404, apply `verb`, map the
    model's refusal, re-read. `supersede` also loads its absorber and stays apart."""
    findings = _load_or_404(request.finding_ids, findings_repo)
    with _refusals_mapped():
        verb(findings, note=request.note, actor=identity.user_id)
    return _reread(findings, findings_repo, projects)


@contextmanager
def _refusals_mapped() -> Generator[None, None, None]:
    """A finding verb's domain refusals, mapped: a state the verb is illegal from, or a write
    that kept losing to concurrent ones, is 409; a blank note, a duplicate id, a self-naming or
    non-live absorber is 422."""
    try:
        yield
    except FindingTransitionRefused as exc:
        raise ProblemHTTPException(partial(problems_chunks.finding_transition_refused_problem, str(exc))) from exc
    except FindingWriteContended as exc:
        raise ProblemHTTPException(partial(problems_chunks.finding_write_contended_problem, str(exc))) from exc
    except FindingNoteRequiredError as exc:
        raise ProblemHTTPException(partial(problems_chunks.finding_note_required_problem, str(exc))) from exc
    except DuplicateFindingError as exc:
        raise ProblemHTTPException(partial(problems_chunks.duplicate_finding_problem, str(exc))) from exc
    except FindingSupersedesItself as exc:
        raise ProblemHTTPException(partial(problems_chunks.finding_supersedes_itself_problem, str(exc))) from exc
    except AbsorberNotLive as exc:
        raise ProblemHTTPException(partial(problems_chunks.absorber_not_live_problem, str(exc))) from exc


@router.post("/findings/resolve", response_model=list[FindingView])
@inject_sync
def resolve_findings(
    request: FindingExitRequest,
    findings_repo: Findings,
    exits: Exits,
    projects: Projects,
    identity: Annotated[ResolvedIdentity, Depends(require(Permission.CHUNK_CONTROL))],
) -> list[FindingView]:
    """Resolve every finding in `finding_ids`, recording NOTE: the work that answers a
    finding landed. 404 for an unknown id, 409 for a finding already exited (reopen it
    first), 422 for a blank note or a duplicate id. A hand resolution names
    no garden proposal — that attribution happens only when a delivery lands."""
    return _exit_verb(request, findings_repo, exits, projects, identity, exits.resolve)


@router.post("/findings/confirm-gone", response_model=list[FindingView])
@inject_sync
def confirm_gone_findings(
    request: FindingExitRequest,
    findings_repo: Findings,
    exits: Exits,
    projects: Projects,
    identity: Annotated[ResolvedIdentity, Depends(require(Permission.CHUNK_CONTROL))],
) -> list[FindingView]:
    """Confirm by hand that every finding in `finding_ids` no longer reproduces,
    recording NOTE. 404 for an unknown id, 409 for a finding already exited, 422 for a
    blank note or a duplicate id."""
    return _exit_verb(request, findings_repo, exits, projects, identity, exits.confirm_gone)


@router.post("/findings/wont-fix", response_model=list[FindingView])
@inject_sync
def wont_fix_findings(
    request: FindingExitRequest,
    findings_repo: Findings,
    exits: Exits,
    projects: Projects,
    identity: Annotated[ResolvedIdentity, Depends(require(Permission.CHUNK_CONTROL))],
) -> list[FindingView]:
    """Withdraw every finding in `finding_ids` as won't-fix, recording NOTE: the ground
    hasn't moved, a person has decided it doesn't merit standing regardless. 404 for an
    unknown id, 409 for a finding already exited, 422 for a blank note or a duplicate id."""
    return _exit_verb(request, findings_repo, exits, projects, identity, exits.wont_fix)


@router.post("/findings/not-a-finding", response_model=list[FindingView])
@inject_sync
def not_a_finding_findings(
    request: FindingExitRequest,
    findings_repo: Findings,
    exits: Exits,
    projects: Projects,
    identity: Annotated[ResolvedIdentity, Depends(require(Permission.CHUNK_CONTROL))],
) -> list[FindingView]:
    """Withdraw every finding in `finding_ids` as not a finding, recording NOTE. 404 for
    an unknown id, 409 for a finding already exited, 422 for a blank note or a duplicate id."""
    return _exit_verb(request, findings_repo, exits, projects, identity, exits.not_a_finding)


@router.post("/findings/supersede", response_model=list[FindingView])
@inject_sync
def supersede_findings(
    request: FindingSupersedeRequest,
    findings_repo: Findings,
    exits: Exits,
    projects: Projects,
    identity: Annotated[ResolvedIdentity, Depends(require(Permission.CHUNK_CONTROL))],
) -> list[FindingView]:
    """Withdraw every finding in `finding_ids` as superseded by `superseded_by`,
    recording NOTE. 404 for an unknown id in either `finding_ids` or `superseded_by`
    (checked first, so a self-naming unknown id is 404), 409 for a finding already exited,
    422 for a blank note, a duplicate id, a self-superseding id, or a `superseded_by` that
    isn't itself live."""
    findings = _load_or_404(request.finding_ids, findings_repo)
    (absorber,) = _load_or_404([request.superseded_by], findings_repo)
    with _refusals_mapped():
        exits.supersede(findings, absorber, note=request.note, actor=identity.user_id)
    return _reread(findings, findings_repo, projects)


@router.post("/findings/reopen", response_model=list[FindingView])
@inject_sync
def reopen_findings(
    request: FindingExitRequest,
    findings_repo: Findings,
    exits: Exits,
    projects: Projects,
    identity: Annotated[ResolvedIdentity, Depends(require(Permission.CHUNK_CONTROL))],
) -> list[FindingView]:
    """Reopen every finding in `finding_ids`, undoing whichever exit or `gone` fact was
    newest, recording NOTE. 404 for an unknown id, 409 for a finding already live, 422 for
    a blank note or a duplicate id."""
    return _exit_verb(request, findings_repo, exits, projects, identity, exits.reopen)
