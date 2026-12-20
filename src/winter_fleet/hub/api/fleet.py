"""The runner-facing fleet router — every runner->hub call under ``/api/fleet/*`` but the token-identity read.

Enforcement is structural: the router's own ``dependencies`` authenticate a fleet verb *because of where it
is mounted*, and the caller is always the runner its bearer token names (:meth:`FleetRequest.caller_id`) — a
``runner_id`` a request body carries is never read. A route addressing a runner or a route by id confines it
to the caller through :meth:`FleetRequest.assert_owns`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from packaging.version import InvalidVersion

from winter_fleet.foundation.claim_denials import ClaimDenialReason
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.roles import collaborator, dto
from winter_fleet.hub.api import chunk_events, node_steps, problems, runner_old_form
from winter_fleet.hub.api import chunk_statuses as chunk_statuses_api
from winter_fleet.hub.api import chunks as chunks_api
from winter_fleet.hub.api import questions as questions_api
from winter_fleet.hub.api import queue as queue_api
from winter_fleet.hub.api import runners as runners_api
from winter_fleet.hub.api import system_artifacts as system_artifacts_api
from winter_fleet.hub.api import transcripts as transcripts_api
from winter_fleet.hub.api.analytics import (
    EventScopeFilters,
    ScopeFilters,
    counts_response,
    named_counts,
    named_spend,
    operational_criteria,
    spend_response,
)
from winter_fleet.hub.api.auth import (
    RunnerPrincipal,
    require_runner_principal,
    require_runner_principal_even_if_retired,
)
from winter_fleet.hub.api.auth_session import AdmittedTenant, resolve_tenant, tenant_bound
from winter_fleet.hub.api.chunk_detail import ChunkDetailLoader
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.chunk_views import ChunkViewAssembler
from winter_fleet.hub.api.decisions import to_decision_view
from winter_fleet.hub.api.findings import finding_view
from winter_fleet.hub.api.garden_proposals import garden_proposal_view
from winter_fleet.hub.api.ingest_broadcast import IngestBroadcast, pushed_facts
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.problem_rendering import PROBLEM_MEDIA_TYPE, problem_response
from winter_fleet.hub.api.project_labels import ProjectLabels
from winter_fleet.hub.api.project_params import QueryProject
from winter_fleet.hub.api.request_config import request_config
from winter_fleet.hub.api.request_graphs import RequestGraphs
from winter_fleet.hub.api.scopes import scope_view
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.delivery.flow_driver import StepWake
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    WorkRefLabel,
)
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.config.check_definitions import CheckConfigurationError
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository, RepositoryId
from winter_fleet.hub.domain.delivery.flows import Flow, describe_standing
from winter_fleet.hub.domain.delivery.node_defaults import LiveNodeDefaults
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlows
from winter_fleet.hub.domain.execution.apply import ApplyService
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_ENFORCE
from winter_fleet.hub.domain.execution.auth.shell import ShellAttempt, ShellNotHeld, StaleCheckAttempt
from winter_fleet.hub.domain.execution.check_plan import CheckPlans, UnknownPlanChunk
from winter_fleet.hub.domain.execution.claim import (
    ClaimConflict,
    ClaimDeniedDependency,
    ClaimDeniedIncompatible,
    ClaimDeniedNotReady,
    ClaimDeniedPaused,
    ClaimDeniedTerminal,
    ClaimDeniedUnregistered,
    ClaimDeniedVersionRefused,
    ClaimService,
    RekeyDeniedNotHolder,
    RekeyDeniedTerminal,
)
from winter_fleet.hub.domain.execution.completion import MigrationTargets
from winter_fleet.hub.domain.execution.decisions import DecisionService
from winter_fleet.hub.domain.execution.envelope import Envelope, LatestArtifacts, NoCurrentNode
from winter_fleet.hub.domain.execution.facts import FactIngestService
from winter_fleet.hub.domain.execution.release import ReleaseRefused, ReleaseService
from winter_fleet.hub.domain.execution.submissions import Completion
from winter_fleet.hub.domain.garden.delivery.stage_check import GardenStageCheck
from winter_fleet.hub.domain.garden.findings.bucket import FindingBucketReader
from winter_fleet.hub.domain.garden.proposals.model import RoutineGardenProposalReader, RoutineProposalState
from winter_fleet.hub.domain.garden.proposals.resolution import AnsweredFindingsReader
from winter_fleet.hub.domain.garden.run_context import IReadRunContextRepository, RunContext
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository
from winter_fleet.hub.domain.graph.model import FollowLatest, Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.pagination import DEFAULT_LIMIT, MAX_LIMIT, MalformedCursor
from winter_fleet.hub.domain.observability.analytics.operational import IReadOperationalAnalytics
from winter_fleet.hub.domain.observability.analytics.queries import IReadAnalyticsEventQueries
from winter_fleet.hub.domain.observability.transcripts import (
    IReadTranscriptSegments,
    LeaseSegmentsNotOwned,
    TranscriptIngestService,
    refuse_foreign_lease_read,
)
from winter_fleet.hub.domain.operations.pause import PauseService
from winter_fleet.hub.domain.projects.checks import SelectedCheck
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectId
from winter_fleet.hub.domain.runners.bindings import WorkEligibility, flag_bindings, offered_projects
from winter_fleet.hub.domain.runners.host import IReadHostRegistry
from winter_fleet.hub.domain.runners.registration import (
    DeclaredSubscription,
    DuplicateCapabilityHarness,
    IReadRunnerRegistry,
    RunnerBinding,
    RunnerCapability,
    RunnerDeclining,
    RunnerNeverConnected,
    RunnerRetired,
)
from winter_fleet.hub.domain.runners.version import RunnerVersionRefused
from winter_fleet.hub.domain.runners.version_window import line_of
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.settings.service import HubSettingsAuthoring
from winter_fleet.hub.system_artifacts import PackagedSystemArtifacts
from winter_fleet.hub.tenancy import StoreScope
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry
from winter_fleet.wire.analytics import AnalyticsCountsResponse, AnalyticsSpendResponse
from winter_fleet.wire.attachments import ArtifactCheckRequest, ArtifactCheckResponse
from winter_fleet.wire.check_plan import Candidate, Plan, PlanRequest
from winter_fleet.wire.chunk import (
    ChunkDetail,
    ChunkStatusView,
    ChunkSummary,
    HubAdvanceResponse,
    WorkItemsView,
)
from winter_fleet.wire.completion import CompletionSubmission
from winter_fleet.wire.decision import DecisionSubmission, OpenDecisionsResponse
from winter_fleet.wire.envelope import ApplyResponse, EnvelopeArtifact, NodeEnvelope
from winter_fleet.wire.facts import (
    RunnerFactAck,
    RunnerFactBatch,
)
from winter_fleet.wire.finding import FindingView
from winter_fleet.wire.fleet import FleetSummaryView
from winter_fleet.wire.garden_proposal import GardenProposalsPageView, GardenProposalView
from winter_fleet.wire.question import QuestionView
from winter_fleet.wire.queue import QueuePeekRequest, QueuePeekResponse, RepositoryTarget
from winter_fleet.wire.release import (
    ActiveDormantReleaseRequest,
    IncompleteBindingReleaseRequest,
    ReleaseRequest,
    ReleaseResponse,
    ThrottleReleaseRequest,
)
from winter_fleet.wire.route import (
    RouteClaim,
    RouteClaimResponse,
    RouteTokenRekeyResponse,
)
from winter_fleet.wire.runner import (
    RunnerRegistrationRequest,
    RunnerRegistrationResponse,
    RunnerView,
    VersionWindowView,
)
from winter_fleet.wire.scope import ScopeView
from winter_fleet.wire.system_artifact import SystemArtifactView
from winter_fleet.wire.transcript_segment import LeaseTranscriptView, TranscriptSegmentAck, TranscriptSegmentBatch
from winter_fleet.wire.vocabulary import open_value

_log = get_logger("winter_fleet.hub.fleet")

router = APIRouter(
    prefix="/api/fleet", tags=["fleet"], dependencies=[Depends(require_runner_principal), Depends(tenant_bound)]
)

#: The claim route's own router: gated by the principal *without* the retirement refusal, because a retired
#: runner's claim is refused in-domain with the paused-denial body older runners parse.
claim_router = APIRouter(
    prefix="/api/fleet",
    tags=["fleet"],
    dependencies=[Depends(require_runner_principal_even_if_retired), Depends(tenant_bound)],
)


@inject_sync
def _live_settings(authoring: FromDishka[HubSettingsAuthoring | None]) -> bool:
    return authoring is not None


@collaborator
@dataclass(frozen=True)
class FleetRequest:
    """One fleet-router call: the runner its bearer token names, the hub policy it is judged under,
    and the tenant that runner was added in — its scope and its name."""

    principal: RunnerPrincipal
    config: HubConfig
    scope: StoreScope
    tenant_name: str
    live_settings: bool = False

    @classmethod
    def of(
        cls,
        principal: Annotated[RunnerPrincipal, Depends(require_runner_principal)],
        tenant: Annotated[AdmittedTenant, Depends(resolve_tenant)],
        config: Annotated[HubConfig, Depends(request_config)],
        live_settings: Annotated[bool, Depends(_live_settings)],
    ) -> FleetRequest:
        return cls(
            principal,
            config,
            tenant.scope,
            tenant.name,
            live_settings,
        )

    @classmethod
    def of_even_if_retired(
        cls,
        principal: Annotated[RunnerPrincipal, Depends(require_runner_principal_even_if_retired)],
        tenant: Annotated[AdmittedTenant, Depends(resolve_tenant)],
        config: Annotated[HubConfig, Depends(request_config)],
        live_settings: Annotated[bool, Depends(_live_settings)],
    ) -> FleetRequest:
        return cls(
            principal,
            config,
            tenant.scope,
            tenant.name,
            live_settings,
        )

    @property
    def route_token_mode(self) -> str:
        return self.config.route_token_mode

    @property
    def produces_mode(self) -> str:
        return self.config.produces_mode

    @property
    def follow_latest(self) -> bool:
        return bool(self.config.follow_latest)

    def caller_id(self) -> str:
        """The calling runner's id — the bearer-token principal's, the one identity a fleet call
        carries; the gate has already refused a call whose token resolved to no runner."""
        return self.principal.runner_id

    def assert_owns(self, runner_id: str) -> None:
        """Refuse with 403 a call on a runner, or a runner's route, other than the caller's own."""
        if self.principal.runner_id == runner_id:
            return
        _log.warning("runner_id mismatch", declared_runner_id=runner_id, token_runner_id=self.principal.runner_id)
        raise ProblemHTTPException(
            partial(problems.runner_ownership_problem, caller_id=self.principal.runner_id, runner_id=runner_id)
        )


Records = FromDishka[IReadChunkRecordRepository]
RunContexts = FromDishka[IReadRunContextRepository]
StageCheck = FromDishka[GardenStageCheck]
Buckets = FromDishka[FindingBucketReader]
RoutineProposals = FromDishka[RoutineGardenProposalReader]
Scopes = FromDishka[IReadScopeRepository]
Answered = FromDishka[AnsweredFindingsReader]
ProjectReads = FromDishka[IReadProjectRepository]
Graphs = FromDishka[IReadGraphRepository]
Frames = FromDishka[ChunkFrameLoader]
DecisionReads = FromDishka[IReadChunkDecisionsRepository]
Claims = FromDishka[ClaimService]
Releases = FromDishka[ReleaseService]
Applies = FromDishka[ApplyService]
Decisions = FromDishka[DecisionService]
Facts = FromDishka[FactIngestService]


def _demand_lease_owner(principal: RunnerPrincipal, owning_runner_id: str | None) -> None:
    """The lease-transcript read route's ownership gate, mapped — raises on a mismatch;
    :func:`refuse_foreign_lease_read` decides."""
    try:
        refuse_foreign_lease_read(owning_runner_id, requesting_runner_id=principal.runner_id)
    except LeaseSegmentsNotOwned as exc:
        # The owning runner's id stays out of the response — logged server-side instead,
        # where an operator, not another runner, can see it.
        _log.warning(
            "lease-transcript ownership mismatch",
            owning_runner_id=exc.owning_runner_id,
            requesting_runner_id=exc.requesting_runner_id,
        )
        raise ProblemHTTPException(partial(problems.lease_ownership_problem, exc)) from exc


def _migration_targets(
    graphs: RequestGraphs, chunk: Chunk, graph: Graph, completion: Completion, *, follow_latest_default: bool
) -> MigrationTargets:
    """Resolve the graphs one completion may move the chunk onto, loading none ``graphs`` already holds;
    :class:`MigrationTargets` decides."""
    cross_graph_name = MigrationTargets.cross_graph_name(graph, completion)
    intent = chunk.intended_migration
    intent_graph = graphs.get(intent.graph_id) if intent is not None else None
    return MigrationTargets.of(
        chunk,
        graph,
        cross_graph=graphs.get_enabled_by_name(cross_graph_name) if cross_graph_name is not None else None,
        intent_graph=intent_graph,
        intent_retired=intent_graph is not None and graphs.repository.is_retired(intent_graph.graph_id),
        follow_latest=FollowLatest.of(
            graphs.repository.follow_latest(graph.graph_id), hub_default=follow_latest_default
        ),
        newest_same_name=graphs.get_enabled_by_name(graph.name) if intent is None else None,
    )


# Fleet-side counterparts — delegate to the shared rendering, never duplicate it.


@router.get("/queue/peek", response_model=QueuePeekResponse)
@inject_sync
def peek_queue(
    queues: FromDishka[queue_api.QueueViewAssembler],
    facts: FromDishka[IReadChunkFactsRepository],
    project: QueryProject,
) -> QueuePeekResponse:
    """Legacy ready queue in claim order (urgency before rank), excluding graphs with shell nodes.
    ``?project=`` narrows it to that project's chunks. Both filters preserve whole-queue positions.
    Use ``POST /queue/peek`` for capability matching and shell work."""
    statuses = facts.load_live_statuses()
    return queues.legacy_peek(statuses, project=project)


@router.post("/queue/peek", response_model=QueuePeekResponse)
@inject_sync
def peek_matched_queue(
    request: QueuePeekRequest,
    queues: FromDishka[queue_api.QueueViewAssembler],
    facts: FromDishka[IReadChunkFactsRepository],
    registry: FromDishka[IReadRunnerRegistry],
    hosts: FromDishka[IReadHostRegistry],
    principal: Annotated[RunnerPrincipal, Depends(require_runner_principal)],
) -> QueuePeekResponse:
    """The matched fleet peek — at most one ready entry of a project the calling principal
    serves that it can both work (its declared capabilities admit the entry) and claim (not
    dependency-blocked), with the request's match policy applied to both. The served set is
    the principal's stored declaration less what its host's report withholds (a binding whose workspace the host has
    not reported, or every binding under an unrostered subscription), narrowed to ``project`` or
    ``projects`` when sent; a runner serving nothing is offered nothing."""
    registration = registry.get_runner(principal.runner_id)
    host = None
    if registration is not None and registration.host_id is not None:
        host = hosts.get_host(registration.host_id)
    served: frozenset[str] = (
        frozenset() if registration is None else offered_projects(registration, host, projects=request.projects)
    )
    statuses = facts.load_live_statuses()
    return queues.matched_peek(
        statuses, request, served=served, eligibility=WorkEligibility(registration, host) if registration else None
    ).view


@router.get("/system-artifacts", response_model=list[SystemArtifactView])
@inject_sync
def list_system_artifacts_route(packaged: FromDishka[PackagedSystemArtifacts]) -> list[SystemArtifactView]:
    """The full ``system``-scoped artifact set — resolved at call time off the packaged
    set, pinned to no chunk or lease."""
    return system_artifacts_api.list_system_artifacts(packaged)


@router.get("/system-artifacts/{name:path}", response_model=SystemArtifactView)
@inject_sync
def get_system_artifact_route(
    name: str, packaged: FromDishka[PackagedSystemArtifacts], http_request: Request
) -> SystemArtifactView | JSONResponse:
    """One published system artifact by its slash-bearing name; ``404`` unknown."""
    try:
        return system_artifacts_api.get_system_artifact(name, packaged)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_404_NOT_FOUND:
            raise
        return problem_response(
            problems.system_artifact_not_found_problem(name, instance=http_request.url.path),
        )


@router.get("/chunks/{chunk_id}", response_model=ChunkDetail)
@inject_sync
def get_chunk(chunk_id: str, loader: FromDishka[ChunkDetailLoader]) -> ChunkDetail:
    """The runner's chunk-status poll — the same aggregate as ``GET /api/chunks/{chunk_id}``."""
    return chunks_api.chunk_detail(chunk_id, loader)


@router.get("/chunk-statuses", response_model=list[ChunkStatusView])
@inject_sync
def get_chunk_statuses(
    chunk_id: Annotated[list[str], Query()],
    facts: FromDishka[IReadChunkFactsRepository],
    route: FromDishka[IReadChunkRouteRepository],
    decisions: FromDishka[IReadChunkDecisionsRepository],
    records: Records,
    projects: ProjectReads,
) -> list[ChunkStatusView]:
    """The runner tick's slim batch status read — repeatable ``chunk_id``;
    an unknown or ephemeral id is omitted, never a 404."""
    reads = chunk_statuses_api.ChunkStatusReads(facts, route, decisions, records, projects)
    return chunk_statuses_api.chunk_statuses(chunk_id, reads)


@router.get("/chunks/{chunk_id}/work-items", response_model=WorkItemsView)
@inject_sync
def get_work_items(
    chunk_id: str,
    records: FromDishka[IReadChunkRecordRepository],
    work_refs: FromDishka[LiveHolderReads],
    sources: FromDishka[IWorkSourceRegistry],
    clock: FromDishka[IClock],
    runners: FromDishka[IReadRunnerRegistry],
) -> WorkItemsView:
    """The chunk's work items, read with a runner's own bearer token — the same view as
    ``GET /api/chunks/{chunk_id}/work-items``."""
    return chunks_api.chunk_work_items(chunk_id, records, work_refs, sources, clock, runners)


# The fleet-side `/pm-items` path, a deprecated alias onto the work-items handler; the rationale is
# :mod:`winter_fleet.hub.api.chunks`'s.
router.add_api_route(
    "/chunks/{chunk_id}/pm-items",
    get_work_items,
    methods=["GET"],
    response_model=WorkItemsView,
    deprecated=True,
    name="fleet_get_pm_items_deprecated_alias",
    summary="Deprecated alias for GET /fleet/chunks/{chunk_id}/work-items",
    description=(
        "Deprecated: use `GET /fleet/chunks/{chunk_id}/work-items`, which "
        "this path aliases onto the identical handler and returns the identical view."
    ),
)


@router.post("/chunks/{chunk_id}/pause", response_model=ChunkSummary, status_code=status.HTTP_202_ACCEPTED)
@inject_sync
def pause_chunk(
    chunk_id: str,
    records: FromDishka[IReadChunkRecordRepository],
    pauses: FromDishka[PauseService],
    frames: FromDishka[ChunkFrameLoader],
    events: FromDishka[EventBroker],
    views: FromDishka[ChunkViewAssembler],
) -> ChunkSummary:
    """Pause the chunk with a runner's own bearer token — the same transition as the
    operator route, recorded as ``operator``."""
    return chunks_api.paused(chunk_id, "operator", records, pauses, frames, events, views)


@router.post("/chunks/{chunk_id}/resume", response_model=ChunkSummary, status_code=status.HTTP_202_ACCEPTED)
@inject_sync
def resume_chunk(
    chunk_id: str,
    records: FromDishka[IReadChunkRecordRepository],
    pauses: FromDishka[PauseService],
    frames: FromDishka[ChunkFrameLoader],
    events: FromDishka[EventBroker],
    views: FromDishka[ChunkViewAssembler],
) -> ChunkSummary:
    """Resume the chunk with a runner's own bearer token. Takes no body, so the
    resume is always recorded as ``operator``."""
    return chunks_api.resumed(chunk_id, "operator", records, pauses, frames, events, views)


@router.get("/summary", response_model=FleetSummaryView)
@inject_sync
def fleet_summary(facts: FromDishka[IReadChunkFactsRepository]) -> FleetSummaryView:
    """The fleet-pulse counts, read with a runner's own bearer token. Fleet-router-only:
    this read has no anonymous counterpart."""
    return chunks_api.FleetPulse(facts).view()


@router.get("/questions/{question_id}", response_model=QuestionView)
@inject_sync
def get_question(
    question_id: str,
    question_reads: FromDishka[IReadChunkQuestionsRepository],
    facts: FromDishka[IReadChunkFactsRepository],
    runners: runners_api.Runners,
    projects: ProjectReads,
) -> QuestionView:
    """The runner's answer poll before it resumes the dormant session."""
    row = question_reads.get_question(question_id)
    if row is None:
        raise ProblemHTTPException(partial(problems.question_not_found_problem, question_id))
    labels = ProjectLabels.read(projects, [row.project_id])
    return questions_api.question_view(
        row,
        runners.names_for([row.runner_id]),
        labels.fields(row.project_id),
        superseded_by_restart=facts.restarted_past(row.chunk_id, row.epoch),
    )


@router.get("/chunks/{chunk_id}/artifacts", response_model=list[EnvelopeArtifact])
@inject_sync
def get_chunk_artifacts(
    chunk_id: str, records: Records, artifacts: FromDishka[IReadChunkArtifactsRepository]
) -> list[EnvelopeArtifact]:
    """Latest node artifacts, including those of ended chunks."""
    if not records.exists(chunk_id):
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    return node_steps.carried_artifacts(LatestArtifacts.of(artifacts.load_latest_artifacts(chunk_id)).carried)


def _incompatible_holder(exc: ClaimDeniedIncompatible, request: Request) -> JSONResponse:
    return problem_response(problems.claim_incompatible_problem(exc, instance=request.url.path))


@router.get("/chunks/{chunk_id}/envelope", response_model=NodeEnvelope)
@inject_sync
def get_envelope(
    chunk_id: str,
    claims: Claims,
    http_request: Request,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
    records: Records,
    graphs: Graphs,
    facts: FromDishka[IReadChunkFactsRepository],
    artifacts: FromDishka[IReadChunkArtifactsRepository],
    label: FromDishka[WorkRefLabel],
) -> NodeEnvelope | JSONResponse:
    """The chunk's current node envelope, idempotent — the lost-apply re-read."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    graph = graphs.get(chunk.graph_id)
    if graph is None:
        raise ProblemHTTPException(problems.pinned_graph_missing_problem)
    chunk_facts = ChunkFacts.or_default(facts.load_facts(chunk_id))
    try:
        envelope = Envelope.current(
            chunk,
            graph,
            chunk_facts,
            artifacts.load_latest_artifacts(chunk_id),
            label=label,
        )
        claims.require_compatible_holder(envelope, runner_id=fleet.caller_id())
    except ClaimDeniedIncompatible as exc:
        return _incompatible_holder(exc, http_request)
    except NoCurrentNode as exc:
        raise ProblemHTTPException(partial(problems.no_current_node_problem, exc)) from exc
    return node_steps.node_envelope(envelope)


def _candidate(item: SelectedCheck) -> Candidate:
    repo = item.repository
    branch = item.branch
    target = None
    if repo is not None and branch is not None:
        target = RepositoryTarget(
            repository_id=repo.repository_id,
            repository_slug=repo.repository_slug,
            owner=repo.owner,
            repo=repo.repo,
            base_branch=branch.base_branch,
            inherited=branch.inherited,
            history=open_value(RepositoryHistory, branch.history),
        )
    return Candidate(
        slug=item.definition.slug,
        timeout_seconds=item.timeout_seconds,
        command=item.definition.command,
        policy=item.definition.policy,
        target=target,
        origins=list(item.origins),
        repository_name=repo.repository_name if repo else None,
    )


@router.post("/chunks/{chunk_id}/check-plan", response_model=Plan)
@inject_sync
def check_plan(
    chunk_id: str,
    body: PlanRequest,
    http_request: Request,
    response: Response,
    plans: FromDishka[CheckPlans],
    records: Records,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> Plan | JSONResponse:
    """Resolve command definitions only for the authenticated current shell attempt."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    attempt = ShellAttempt(fleet.caller_id(), body.route_token, body.lease_id, body.epoch, body.from_node_id)
    try:
        plan = plans.resolve(chunk, attempt)
    except ClaimDeniedIncompatible as exc:
        return _incompatible_holder(exc, http_request)
    except UnknownPlanChunk as exc:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id)) from exc
    except ShellNotHeld as exc:
        raise ProblemHTTPException(problems.check_plan_not_held_problem) from exc
    except StaleCheckAttempt as exc:
        raise ProblemHTTPException(problems.stale_check_attempt_problem) from exc
    except CheckConfigurationError as exc:
        raise ProblemHTTPException(problems.unreadable_check_config_problem) from exc
    response.headers["Cache-Control"] = "no-store"
    return Plan(
        project_id=plan.project_id,
        candidates=[_candidate(c) for c in plan.candidates],
        timeout_seconds=plan.timeout_seconds,
    )


@router.post("/chunks/{chunk_id}/artifact-check", response_model=ArtifactCheckResponse)
@inject_sync
def check_artifact(
    chunk_id: str, body: ArtifactCheckRequest, records: Records, graphs: Graphs, stage_check: StageCheck
) -> ArtifactCheckResponse:
    """The verdict on content a worker is about to stage under ``body.name``: the delivery-time refusal when
    the chunk's graph owes the name a format the content fails. The verdict rides a ``200`` body — a
    ``4xx`` here is a failed request, never a refusal. 404 for an unknown chunk."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    graph = graphs.get(chunk.graph_id)
    if graph is None:
        raise ProblemHTTPException(problems.pinned_graph_missing_problem)
    return ArtifactCheckResponse(refusal=stage_check.refusal(graph, body.name, body.content))


def _routine_run_or_404(
    chunk_id: str, records: IReadChunkRecordRepository, run_contexts: IReadRunContextRepository
) -> RunContext:
    """The run context that gates a worker's fleet-scoped read — 404 both for an
    unknown chunk and for one carrying no run context (not a routine run), returning the
    chunk's :class:`RunContext`."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    run = run_contexts.for_chunk(chunk)
    if run is None:
        raise ProblemHTTPException(partial(problems.no_run_context_problem, chunk_id))
    return run


@router.get("/chunks/{chunk_id}/garden/findings", response_model=list[FindingView])
@inject_sync
def get_garden_findings(
    chunk_id: str, records: Records, run_contexts: RunContexts, buckets: Buckets, projects: ProjectReads
) -> list[FindingView]:
    """A worker's finding bucket — exactly the findings its delivery may cite; the
    chunk's own run context derives the routine and scope, no caller flag can name another.
    404 for an unknown chunk or one with no run context (not a routine run)."""
    run = _routine_run_or_404(chunk_id, records, run_contexts)
    citable = buckets.for_run(run).citable
    labels = ProjectLabels.read(projects, (f.project_id for f in citable))
    return [finding_view(f, labels.fields(f.project_id)) for f in citable]


@router.get("/chunks/{chunk_id}/garden/proposals", response_model=list[GardenProposalView])
@inject_sync
def get_garden_proposals(
    chunk_id: str,
    records: Records,
    run_contexts: RunContexts,
    routine_proposals: RoutineProposals,
    projects: ProjectReads,
    state: Annotated[RoutineProposalState, Query()] = RoutineProposalState.OPEN,
) -> list[GardenProposalView]:
    """A worker's own routine's garden proposals, filtered by `state` (`open` by
    default, plus `closed` and `all`, each closed entry carrying its closure) — the
    chunk's own run context derives the routine; no caller-supplied flag can name
    another, and no scope filter applies (a proposal carries no scope column). 404 both
    for an unknown chunk and for one carrying no run context (not a routine run): a
    chunk with nothing to read is refused rather than answered with an empty bucket.

    Unpaged, kept for a previous-minor runner that reads the whole docket in one request;
    `/garden/proposals/page` is the bounded form current runners follow."""
    run = _routine_run_or_404(chunk_id, records, run_contexts)
    labels = ProjectLabels.read(projects, [run.project_id]).fields(run.project_id)
    return [
        garden_proposal_view(p, closure, labels)
        for p, closure in routine_proposals.list_for_routine(run.project_id, run.routine_name, state)
    ]


@router.get("/chunks/{chunk_id}/garden/proposals/page", response_model=GardenProposalsPageView)
@inject_sync
def get_garden_proposals_page(
    chunk_id: str,
    records: Records,
    run_contexts: RunContexts,
    routine_proposals: RoutineProposals,
    projects: ProjectReads,
    state: Annotated[RoutineProposalState, Query()] = RoutineProposalState.OPEN,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> GardenProposalsPageView:
    """One keyset page of `get_garden_proposals`'s docket, newest first — the same filters and
    404s, `limit` bounding what the request reads however long the routine's history; follow
    `next_cursor` until it is `None` for the whole docket. 422 on a cursor this route did not issue."""
    run = _routine_run_or_404(chunk_id, records, run_contexts)
    labels = ProjectLabels.read(projects, [run.project_id]).fields(run.project_id)
    try:
        pairs, next_cursor = routine_proposals.list_page_for_routine(
            run.project_id, run.routine_name, state=state, cursor=cursor, limit=limit
        )
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    return GardenProposalsPageView(
        proposals=[garden_proposal_view(p, closure, labels) for p, closure in pairs], next_cursor=next_cursor
    )


@dto
@dataclass(frozen=True)
class AnalyticsWindow:
    """The one filter a worker's fleet-scoped analytics read takes: the window
    — ``since`` required (422 unset), ``until`` optional, both UTC-aware
    instants (``bzh:utc-instants``). No graph, source, or event-shape filter: those stay
    the operator plane's own. Builds the operator plane's own filter types with only the
    window populated, so a fleet route renders through the identical criteria and
    response-shaping helpers the operator route does."""

    since: datetime
    until: datetime | None

    @classmethod
    def of(
        cls,
        since: Annotated[datetime, Query()],
        until: Annotated[datetime | None, Query()] = None,
    ) -> AnalyticsWindow:
        return cls(since, until)

    @property
    def scope(self) -> ScopeFilters:
        return ScopeFilters(graph_id=None, source=None, since=self.since, until=self.until)

    @property
    def event_scope(self) -> EventScopeFilters:
        return EventScopeFilters(
            self.scope, extractor_version=None, harness_id=None, harness_version=None, model=None, effort=None
        )


@router.get("/chunks/{chunk_id}/analytics/counts/files", response_model=AnalyticsCountsResponse)
@inject_sync
def get_chunk_analytics_counts_files(
    chunk_id: str,
    queries: FromDishka[IReadAnalyticsEventQueries],
    records: Records,
    run_contexts: RunContexts,
    window: Annotated[AnalyticsWindow, Depends(AnalyticsWindow.of)],
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> AnalyticsCountsResponse:
    """A worker's own routine-run read of ``GET /api/analytics/counts/files`` — the same
    rows, over the window it names, gated on the chunk carrying a run context rather than
    on operator credentials. ``limit`` as on that route."""
    _routine_run_or_404(chunk_id, records, run_contexts)
    return counts_response(queries.counts_by_file(window.event_scope.criteria, limit=limit))


@router.get("/chunks/{chunk_id}/analytics/counts/skills", response_model=AnalyticsCountsResponse)
@inject_sync
def get_chunk_analytics_counts_skills(
    chunk_id: str,
    queries: FromDishka[IReadAnalyticsEventQueries],
    records: Records,
    run_contexts: RunContexts,
    window: Annotated[AnalyticsWindow, Depends(AnalyticsWindow.of)],
) -> AnalyticsCountsResponse:
    """A worker's own routine-run read of ``GET /api/analytics/counts/skills``."""
    _routine_run_or_404(chunk_id, records, run_contexts)
    return counts_response(queries.counts_by_skill(window.event_scope.criteria))


@router.get("/chunks/{chunk_id}/analytics/counts/agent-types", response_model=AnalyticsCountsResponse)
@inject_sync
def get_chunk_analytics_counts_agent_types(
    chunk_id: str,
    queries: FromDishka[IReadAnalyticsEventQueries],
    records: Records,
    run_contexts: RunContexts,
    window: Annotated[AnalyticsWindow, Depends(AnalyticsWindow.of)],
) -> AnalyticsCountsResponse:
    """A worker's own routine-run read of ``GET /api/analytics/counts/agent-types``."""
    _routine_run_or_404(chunk_id, records, run_contexts)
    return counts_response(queries.counts_by_agent_type(window.event_scope.criteria))


@router.get("/chunks/{chunk_id}/analytics/counts/nodes", response_model=AnalyticsCountsResponse)
@inject_sync
def get_chunk_analytics_counts_nodes(
    chunk_id: str,
    queries: FromDishka[IReadAnalyticsEventQueries],
    records: Records,
    run_contexts: RunContexts,
    window: Annotated[AnalyticsWindow, Depends(AnalyticsWindow.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsCountsResponse:
    """A worker's own routine-run read of ``GET /api/analytics/counts/nodes``."""
    _routine_run_or_404(chunk_id, records, run_contexts)
    return counts_response(named_counts(queries.counts_by_node(window.event_scope.criteria), by_name))


@router.get("/chunks/{chunk_id}/analytics/spend/nodes", response_model=AnalyticsSpendResponse)
@inject_sync
def get_chunk_analytics_spend_nodes(
    chunk_id: str,
    operational: FromDishka[IReadOperationalAnalytics],
    records: Records,
    run_contexts: RunContexts,
    window: Annotated[AnalyticsWindow, Depends(AnalyticsWindow.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsSpendResponse:
    """A worker's own routine-run read of ``GET /api/analytics/spend/nodes``."""
    _routine_run_or_404(chunk_id, records, run_contexts)
    stats = operational.spend_by_node(operational_criteria(window.scope))
    return spend_response(named_spend(stats, by_name))


@router.get("/chunks/{chunk_id}/analytics/spend/graphs", response_model=AnalyticsSpendResponse)
@inject_sync
def get_chunk_analytics_spend_graphs(
    chunk_id: str,
    operational: FromDishka[IReadOperationalAnalytics],
    records: Records,
    run_contexts: RunContexts,
    window: Annotated[AnalyticsWindow, Depends(AnalyticsWindow.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsSpendResponse:
    """A worker's own routine-run read of ``GET /api/analytics/spend/graphs``."""
    _routine_run_or_404(chunk_id, records, run_contexts)
    stats = operational.spend_by_graph(operational_criteria(window.scope))
    return spend_response(named_spend(stats, by_name))


@router.get("/scopes", response_model=list[ScopeView])
@inject_sync
def get_scopes(
    records: Records,
    scopes: Scopes,
    projects: ProjectReads,
    http_request: Request,
    chunk_id: Annotated[str | None, Query()] = None,
) -> list[ScopeView] | JSONResponse:
    """Every scope, newest first, each marked retired or not — the
    deployment's scope vocabulary; with `chunk_id`, only the scopes of that chunk's project, the vocabulary a
    worker on that chunk may name. 404 on an unknown chunk."""
    project_id = None
    if chunk_id is not None:
        chunk = records.get(chunk_id)
        if chunk is None:
            return problem_response(problems.chunk_not_found_problem(chunk_id, instance=http_request.url.path))
        project_id = chunk.require_project()
    listed = scopes.list_all(project_id)
    labels = ProjectLabels.read(projects, (s.project_id for s in listed))
    return [scope_view(s, labels.fields(s.project_id)) for s in listed]


def _answered_findings_or_404(
    chunk_id: str,
    records: IReadChunkRecordRepository,
    answered: AnsweredFindingsReader,
    projects: IReadProjectRepository,
) -> list[FindingView]:
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    findings = answered.resolve_for_chunk(chunk)
    if findings is None:
        raise ProblemHTTPException(partial(problems.no_answered_proposal_problem, chunk_id))
    labels = ProjectLabels.read(projects, (f.project_id for f in findings))
    return [finding_view(f, labels.fields(f.project_id)) for f in findings]


@router.get("/chunks/{chunk_id}/findings", response_model=list[FindingView])
@inject_sync
def get_chunk_findings(
    chunk_id: str, records: Records, answered: Answered, projects: ProjectReads
) -> list[FindingView]:
    """The findings the accepted, minted garden proposals behind the chunk's work items answer — a worker's
    per-chunk read, distinct from ``get_garden_findings``'s routine-run bucket. 404 both
    for an unknown chunk and for one answering no such proposal."""
    return _answered_findings_or_404(chunk_id, records, answered, projects)


@router.get("/chunks/{chunk_id}/findings/{finding_id}", response_model=FindingView)
@inject_sync
def get_chunk_finding(
    chunk_id: str, finding_id: str, records: Records, answered: Answered, projects: ProjectReads
) -> FindingView:
    """One finding within the set the chunk's work items answer — ``get_chunk_findings`` narrowed
    to a single id. An id outside that set is structurally unreachable rather than
    filtered after the fact, so it 404s the same as an id belonging to no proposal at
    all."""
    for finding in _answered_findings_or_404(chunk_id, records, answered, projects):
        if finding.finding_id == finding_id:
            return finding
    raise ProblemHTTPException(partial(problems.finding_not_in_chunk_problem, chunk_id, finding_id))


@router.post("/chunks/{chunk_id}/hub-advance", response_model=HubAdvanceResponse)
@inject_sync
def hub_advance(
    chunk_id: str,
    records: Records,
    graphs: Graphs,
    fact_reads: FromDishka[IReadChunkFactsRepository],
    step_wake: FromDishka[StepWake],
    flows: FromDishka[IReadFlows],
    clock: FromDishka[IClock],
    repository_records: FromDishka[IReadRepositoryRecordRepository],
    node_defaults: FromDishka[LiveNodeDefaults],
) -> HubAdvanceResponse:
    """Wake the hub's flow driver for a chunk parked at a hub command node, and answer where its visit stands in the
    flows it holds — ``detail`` names it. The call never takes a pass itself: ``ran`` is always false."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    graph = graphs.get(chunk.graph_id)
    if graph is None:
        raise ProblemHTTPException(problems.pinned_graph_missing_problem)
    facts = fact_reads.load_facts(chunk_id) or ChunkFacts(minted=True)
    node = facts.hub_advance_node(graph)
    if node is None:
        return HubAdvanceResponse(
            chunk_id=chunk_id, status=facts.status(), ran=False, detail="not parked at a hub command node"
        )
    step_wake.wake()
    epoch = facts.latest_epoch() or 0
    standing = flows.visit_standing(chunk_id, node_id=node.node_id, epoch=epoch)
    return HubAdvanceResponse(
        chunk_id=chunk_id,
        status=facts.status(),
        ran=False,
        detail=describe_standing(
            facts,
            node,
            standing,
            epoch=epoch,
            now=clock.now(),
            flow_name=_flow_namer(repository_records, standing.submission.flows if standing is not None else ()),
            defaults=node_defaults.current(),
        ),
    )


def _flow_namer(repository_records: IReadRepositoryRecordRepository, flows: Sequence[Flow]) -> Callable[[Flow], str]:
    """A flow as an operator names it: its repository and branch. The ``flows``' repository records are read once,
    up front."""
    ids = [RepositoryId(repository_id) for repository_id in sorted({flow.repository_id for flow in flows})]
    records = repository_records.get_many(ids) if ids else {}

    def name(flow: Flow) -> str:
        record = records.get(RepositoryId(flow.repository_id))
        return f"{record.fields.repo if record is not None else flow.repository_id}/{flow.branch}"

    return name


def _legacy_claim_line(registry: IReadRunnerRegistry, runner_id: str) -> bool:
    """Remove this compatibility seam when the supported runner floor reaches 0.6."""
    registration = registry.get_runner(runner_id)
    if registration is None or registration.reported_version is None:
        return False
    try:
        major, minor = line_of(registration.reported_version).split(".")
        return (int(major), int(minor)) < (0, 6)
    except InvalidVersion:
        return False


def _released_claim_response(
    *, kind: str, title: str, detail: str, instance: str, fields: dict[str, object], status_code: int = 409
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        media_type=PROBLEM_MEDIA_TYPE,
        content={
            "type": f"urn:blizzard:problem:claim-{kind}",
            "title": title,
            "detail": detail,
            "instance": instance,
            **fields,
        },
    )


@claim_router.post("/routes", response_model=RouteClaimResponse, status_code=status.HTTP_201_CREATED)
@inject_sync
def claim_route(
    claim: RouteClaim,
    request: Request,
    claims: Claims,
    records: Records,
    graphs: Graphs,
    frames: Frames,
    projects: runners_api.Projects,
    events: runners_api.Events,
    registry: FromDishka[IReadRunnerRegistry],
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of_even_if_retired)],
) -> object:
    """Claim a chunk; 403 if the runner is unregistered, retired, refused on version, or paused at the hub, 409 if
    already claimed, already terminal ({done, stopped}), not ready, standing on an unmet prerequisite, of a project
    the runner does not serve, prepared at repository targets that are not the chunk's, or incompatible with the
    runner's stored capabilities, else the first node envelope."""
    runner_id = fleet.caller_id()
    instance = request.url.path
    chunk = records.get(claim.chunk_id)
    if chunk is None:
        return problem_response(problems.chunk_not_found_problem(claim.chunk_id, instance=instance))
    graph = graphs.get(chunk.graph_id)
    if graph is None:
        return problem_response(problems.pinned_graph_missing_problem(instance=instance))
    change = chunk_events.ChunkChanged.before(frames, chunk.chunk_id)
    try:
        result = claims.claim(
            chunk,
            graph,
            runner_id=runner_id,
            workspace_id=claim.workspace_id,
            shell_checks=claim.shell_checks,
            environment_ids=claim.environment_ids,
            repository_targets=(
                {
                    target.repository_id: (
                        target.base_branch if target.history is None else (target.base_branch, target.history)
                    )
                    for target in claim.repository_targets
                }
                if claim.repository_targets is not None
                else None
            ),
        )
    except RunnerRetired as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="runner-retired",
                title="Claim denied: retired runner",
                detail=str(exc),
                instance=instance,
                status_code=403,
                fields={"status": 403, "chunk_id": claim.chunk_id, "runner_id": exc.runner_id},
            )
        return problem_response(problems.claim_runner_retired_problem(exc, chunk_id=claim.chunk_id, instance=instance))
    except ClaimDeniedPaused as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="paused",
                title="Claim denied: paused runner",
                detail="runner is paused at the hub",
                instance=instance,
                status_code=403,
                fields={"status": 403, "chunk_id": claim.chunk_id, "runner_id": exc.runner_id},
            )
        return problem_response(problems.claim_paused_problem(exc, chunk_id=claim.chunk_id, instance=instance))
    except ClaimDeniedUnregistered as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="runner-unregistered",
                title="Claim denied: unregistered runner",
                detail=str(exc),
                instance=instance,
                status_code=403,
                fields={"status": 403, "chunk_id": claim.chunk_id, "runner_id": exc.runner_id},
            )
        return problem_response(
            problems.claim_runner_unregistered_problem(exc, chunk_id=claim.chunk_id, instance=instance)
        )
    except ClaimDeniedVersionRefused as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="runner-version-refused",
                title="Claim denied: runner version refused",
                detail=str(exc),
                instance=instance,
                status_code=403,
                fields={"status": 403, "chunk_id": claim.chunk_id, "runner_id": exc.runner_id},
            )
        return problem_response(problems.claim_runner_version_problem(exc, chunk_id=claim.chunk_id, instance=instance))
    except ClaimDeniedTerminal as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="terminal",
                title="Claim denied: terminal chunk",
                detail="chunk is terminal",
                instance=instance,
                fields={"chunk_id": exc.chunk_id, "status": exc.status.value},
            )
        return problem_response(problems.claim_terminal_problem(exc, instance=instance))
    except ClaimDeniedNotReady as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="not-ready",
                title="Claim denied: chunk not ready",
                detail=str(exc),
                instance=instance,
                fields={"chunk_id": exc.chunk_id, "status": exc.status.value},
            )
        return problem_response(problems.claim_not_ready_problem(exc, instance=instance))
    except ClaimDeniedDependency as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="dependency",
                title="Claim denied: unmet prerequisite",
                detail="chunk depends on an unmet prerequisite",
                instance=instance,
                fields={"chunk_id": exc.chunk_id, "prerequisite_chunk_id": exc.prerequisite_chunk_id},
            )
        return problem_response(problems.claim_dependency_problem(exc, instance=instance))
    except ClaimDeniedIncompatible as exc:
        project = (
            projects.get(ProjectId(exc.project_id))
            if exc.reason in (ClaimDenialReason.PROJECT, ClaimDenialReason.BINDING) and exc.project_id is not None
            else None
        )
        denial = problems.claim_incompatible_problem(
            exc, instance=instance, project_name=project.slug if project else None
        )
        if _legacy_claim_line(registry, runner_id):
            reason = (
                exc.reason
                if exc.reason in (ClaimDenialReason.PROJECT, ClaimDenialReason.BINDING, ClaimDenialReason.TARGETS)
                else ClaimDenialReason.CAPABILITY
            )
            return _released_claim_response(
                kind="incompatible",
                title="Claim denied: incompatible runner",
                detail=denial.detail
                if reason is not ClaimDenialReason.CAPABILITY
                else "runner capabilities no longer satisfy the chunk's reachable lineage",
                instance=instance,
                fields={"chunk_id": exc.chunk_id, "incompatible_runner_id": exc.runner_id, "reason": reason.value},
            )
        return problem_response(denial)
    except ClaimConflict as exc:
        if _legacy_claim_line(registry, runner_id):
            return _released_claim_response(
                kind="conflict",
                title="Claim conflict",
                detail="chunk already claimed",
                instance=instance,
                fields={"chunk_id": claim.chunk_id, "held_by_runner_id": exc.held_by_runner_id},
            )
        return problem_response(problems.claim_conflict_problem(exc, chunk_id=claim.chunk_id, instance=instance))
    change.publish(cause="claimed", status="running", key=f"route_created:{result.route_id}")
    events.publish_queue_changed()  # the claim removed the chunk from the ready queue
    return RouteClaimResponse(
        chunk_id=result.route.chunk_id,
        runner_id=result.route.runner_id,
        workspace_id=result.route.workspace_id,
        environment_ids=result.route.environment_ids,
        envelope=node_steps.node_envelope(result.envelope),
        route_token=result.route_token,
    )


@router.post("/chunks/{chunk_id}/route-token", response_model=RouteTokenRekeyResponse)
@inject_sync
def rekey_route_token(
    chunk_id: str,
    http_request: Request,
    claims: Claims,
    routes: runners_api.Routes,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> RouteTokenRekeyResponse | JSONResponse:
    """Rotate the chunk's live route capability token — the lost-plaintext recovery for a
    claim whose response was never read back. Confined to the live route's own runner; this route
    presents no chunk-scoped ``route_token`` of its own, which is exactly what it is minting. 403
    when the route's runner is retired; 409 when the chunk has ended."""
    route = routes.route_of(chunk_id)
    if route is None:
        exc = RekeyDeniedNotHolder(chunk_id=chunk_id, holder=None)
        return problem_response(
            problems.rekey_not_holder_problem(exc, caller_id=fleet.caller_id(), instance=http_request.url.path),
        )
    try:
        route_token = claims.rekey(route, runner_id=fleet.caller_id())
    except ClaimDeniedIncompatible as exc:
        return _incompatible_holder(exc, http_request)
    except RekeyDeniedNotHolder as exc:
        return problem_response(
            problems.rekey_not_holder_problem(exc, caller_id=fleet.caller_id(), instance=http_request.url.path),
        )
    except RekeyDeniedTerminal as exc:
        return problem_response(problems.rekey_terminal_problem(exc, instance=http_request.url.path))
    return RouteTokenRekeyResponse(chunk_id=chunk_id, route_token=route_token)


@router.post("/chunks/{chunk_id}/route-token/recovery", response_model=RouteTokenRekeyResponse)
@inject_sync
def rekey_route_token_for_recovery(
    chunk_id: str,
    route_id: str,
    http_request: Request,
    claims: Claims,
    routes: runners_api.Routes,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> RouteTokenRekeyResponse | JSONResponse:
    """Rotate only the observed route, never a replacement held by the same runner."""
    route = routes.route_of(chunk_id)
    if route is None:
        exc = RekeyDeniedNotHolder(chunk_id=chunk_id, holder=None)
        return problem_response(
            problems.rekey_not_holder_problem(exc, caller_id=fleet.caller_id(), instance=http_request.url.path)
        )
    try:
        token = claims.rekey(route, runner_id=fleet.caller_id(), expected_route_id=route_id)
    except ClaimDeniedIncompatible as exc:
        return _incompatible_holder(exc, http_request)
    except RekeyDeniedNotHolder as exc:
        return problem_response(
            problems.rekey_not_holder_problem(exc, caller_id=fleet.caller_id(), instance=http_request.url.path)
        )
    except RekeyDeniedTerminal as exc:
        return problem_response(problems.rekey_terminal_problem(exc, instance=http_request.url.path))
    return RouteTokenRekeyResponse(chunk_id=chunk_id, route_token=token)


@router.post(
    "/chunks/{chunk_id}/release",
    response_model=ReleaseResponse,
)
@inject_sync
def release_chunk(
    chunk_id: str,
    request: ReleaseRequest,
    http_request: Request,
    releases: Releases,
    records: Records,
    frames: Frames,
    events: runners_api.Events,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> object:
    """Give the chunk's route back at its holder's own request, so it re-derives ``ready`` at its
    current node: 200 with the id of the release it recorded; 409 when the chunk moved past
    ``epoch`` or is not running; 403 when the caller does not hold the route or its route token
    does not match; 404 for a chunk the tenant does not hold."""
    runner_id = fleet.caller_id()
    chunk = records.get(chunk_id)
    if chunk is None:
        return problem_response(problems.chunk_not_found_problem(chunk_id, instance=http_request.url.path))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        released_id = releases.release(
            chunk,
            runner_id=runner_id,
            epoch=request.epoch,
            route_token=request.route_token,
            reason=request.reason,
            route_token_mode=fleet.route_token_mode,
        )
    except ReleaseRefused as exc:
        refusal = problems.release_problem(exc, instance=http_request.url.path)
        if refusal is None:
            return problem_response(problems.release_not_holder_problem(exc, instance=http_request.url.path))
        return problem_response(refusal)
    change.publish(cause="released", key=f"route_released:{released_id}", released_by=runner_id, reason=request.reason)
    events.publish_queue_changed()  # a released chunk re-enters the ready queue
    return ReleaseResponse(chunk_id=chunk_id, released_id=released_id)


@router.post("/chunks/{chunk_id}/release-throttled", response_model=ReleaseResponse)
@inject_sync
def release_throttled(
    chunk_id: str,
    request: ThrottleReleaseRequest,
    http_request: Request,
    releases: Releases,
    records: Records,
    frames: Frames,
    events: runners_api.Events,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> object:
    """Release a throttled holder's exact observed route."""
    runner_id = fleet.caller_id()
    chunk = records.get(chunk_id)
    if chunk is None:
        return problem_response(problems.chunk_not_found_problem(chunk_id, instance=http_request.url.path))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        released_id = releases.release(
            chunk,
            runner_id=runner_id,
            epoch=request.epoch,
            route_token=request.route_token,
            reason="throttled",
            route_token_mode=ROUTE_TOKEN_ENFORCE,
            expected_route_id=request.route_id,
        )
    except ReleaseRefused as exc:
        refusal = problems.release_problem(exc, instance=http_request.url.path)
        if refusal is None:
            return problem_response(problems.release_not_holder_problem(exc, instance=http_request.url.path))
        return problem_response(refusal)
    change.publish(cause="released", key=f"route_released:{released_id}", released_by=runner_id, reason="throttled")
    events.publish_queue_changed()
    return ReleaseResponse(chunk_id=chunk_id, released_id=released_id)


@router.post("/chunks/{chunk_id}/release-incomplete-binding", response_model=ReleaseResponse)
@inject_sync
def release_incomplete_binding(
    chunk_id: str,
    request: IncompleteBindingReleaseRequest | ActiveDormantReleaseRequest,
    http_request: Request,
    releases: Releases,
    records: Records,
    frames: Frames,
    events: runners_api.Events,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> object:
    """Release the holder's exact route when its local binding cannot reconstruct it."""
    runner_id = fleet.caller_id()
    chunk = records.get(chunk_id)
    if chunk is None:
        return problem_response(problems.chunk_not_found_problem(chunk_id, instance=http_request.url.path))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        if isinstance(request, ActiveDormantReleaseRequest):
            released_id = releases.release_active_dormant(
                chunk,
                runner_id=runner_id,
                epoch=request.epoch,
                route_id=request.route_id,
                workspace_id=request.workspace_id,
                environment_ids=request.environment_ids,
            )
        else:
            released_id = releases.release_incomplete_binding(
                chunk,
                runner_id=runner_id,
                epoch=request.epoch,
                route_token=request.route_token,
                route_id=request.route_id,
                workspace_id=request.workspace_id,
                environment_ids=request.environment_ids,
                local_environment_ids=request.local_environment_ids,
                local_workspace_ids=request.local_workspace_ids,
            )
    except ReleaseRefused as exc:
        refusal = problems.release_problem(exc, instance=http_request.url.path)
        if refusal is None:
            return problem_response(problems.release_not_holder_problem(exc, instance=http_request.url.path))
        return problem_response(refusal)
    change.publish(cause="released", key=f"route_released:{released_id}", released_by=runner_id, reason=request.kind)
    events.publish_queue_changed()
    return ReleaseResponse(chunk_id=chunk_id, released_id=released_id)


@router.post("/chunks/{chunk_id}/completions", response_model=ApplyResponse)
@inject_sync
def submit_completion(
    chunk_id: str,
    claims: Claims,
    http_request: Request,
    submission: CompletionSubmission,
    applies: Applies,
    records: Records,
    graphs: Graphs,
    frames: Frames,
    chunk_facts: FromDishka[IReadChunkFactsRepository],
    events: runners_api.Events,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> ApplyResponse | JSONResponse:
    """Apply a node-step's completion atomically; reply carries the next envelope; 403 when the
    submitting runner is retired."""
    runner_id = fleet.caller_id()
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    graph = graphs.get(chunk.graph_id)
    if graph is None:
        raise ProblemHTTPException(problems.pinned_graph_missing_problem)
    completion = node_steps.completion_of(submission, runner_id=runner_id)
    held = RequestGraphs.holding(graphs, graph)
    targets = _migration_targets(held, chunk, graph, completion, follow_latest_default=fleet.follow_latest)
    facts = chunk_facts.load_facts(chunk_id)
    prev_status = None if facts is None else facts.status().value
    change = chunk_events.ChunkChanged.of(frames, chunk_id, prev_status=prev_status)
    try:
        result = applies.apply(
            chunk,
            graph,
            facts,
            completion,
            route_token_mode=fleet.route_token_mode,
            produces_mode=fleet.produces_mode,
            targets=targets,
        )
    except ClaimDeniedIncompatible as exc:
        return _incompatible_holder(exc, http_request)
    fresh_migration = result.fresh_migration
    cause = "migrated" if fresh_migration else "node-completed"
    # `key` names the fact this call wrote, per each cause's own mapped fact table:
    # `migration_id` only for a genuine `migrated`, `transition_id` only when a fresh row backs it.
    if fresh_migration:
        key = f"chunk_migrations:{result.migration_id}"
    elif result.transition_id is not None:
        key = f"transitions:{result.transition_id}"
    else:
        key = None
    # The one post-write state: the frame and the gate announcement both read it.
    state = frames.state_after_write(chunk, held)
    change.publish_from(state, cause=cause, key=key)
    if fresh_migration:
        events.publish_queue_changed()  # a fresh migration re-queued the chunk under the target graph
    # A completion landing on a human-judged node opens a graph gate: surface it.
    chunks_api.OpenDecision(events).publish(chunk_id, state.facts, state.chunk)
    if result.envelope is not None:
        try:
            claims.require_compatible_holder(result.envelope, runner_id=runner_id)
        except ClaimDeniedIncompatible as exc:
            return _incompatible_holder(exc, http_request)
    return node_steps.apply_response(result.outcome, detail=result.detail, envelope=result.envelope)


@router.post("/chunks/{chunk_id}/decisions", response_model=ApplyResponse)
@inject_sync
def submit_decision(
    chunk_id: str,
    submission: DecisionSubmission,
    decisions: Decisions,
    records: Records,
    graphs: Graphs,
    frames: Frames,
    events: runners_api.Events,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> ApplyResponse:
    """Runner-config gate: park the chunk on a decision in place of a transition; 403 when the
    submitting runner is retired."""
    runner_id = fleet.caller_id()
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    graph = graphs.get(chunk.graph_id)
    if graph is None:
        raise ProblemHTTPException(problems.pinned_graph_missing_problem)
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    result = decisions.submit(
        chunk,
        graph,
        node_steps.gate_submission_of(submission, runner_id=runner_id),
        route_token_mode=fleet.route_token_mode,
        produces_mode=fleet.produces_mode,
    )
    key = f"decisions:{result.decision_id}" if result.decision_id is not None else None
    written = change.publish(cause="decision-submitted", key=key)
    # The runner-config gate parked the chunk on an open decision: surface it.
    chunks_api.OpenDecision(events).publish(chunk_id, written, chunk)
    return node_steps.apply_response(result.outcome, detail=result.detail)


@router.post("/events", response_model=RunnerFactAck)
@inject_sync
def ingest_runner_facts(
    batch: RunnerFactBatch,
    facts: Facts,
    frames: Frames,
    events: runners_api.Events,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> RunnerFactAck:
    """Land runner-minted facts — idempotent on the batch's per-runner ``seq`` high-water mark,
    with each freshly-applied fact re-broadcast on the SSE stream; 403 when the runner is retired."""
    runner_id = fleet.caller_id()
    runner_name = fleet.principal.runner_name
    broadcast = IngestBroadcast.before_ingest(frames, events, runner_id, batch, runner_name=runner_name)
    result = facts.ingest(
        runner_id, pushed_facts(batch), route_token_mode=fleet.route_token_mode, runner_name=runner_name
    )
    broadcast.publish(result)
    return RunnerFactAck(
        runner_id=runner_id,
        high_water=result.high_water,
        applied=result.applied,
        already_applied=result.already_applied,
        rejected=result.rejected,
        route_ended=result.route_ended,
    )


@router.post("/transcripts", response_model=TranscriptSegmentAck)
@inject_sync
def ingest_transcript_segments(
    batch: TranscriptSegmentBatch,
    ingest: FromDishka[TranscriptIngestService],
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
) -> TranscriptSegmentAck:
    """Land the runner's batched transcript records — the transcript lane's own
    store-and-forward push, distinct from the fact lane at ``POST /api/fleet/events``; 403 when the
    runner is retired."""
    runner_id = fleet.caller_id()
    records = [(record.seq, transcripts_api.to_domain_record(record, runner_id=runner_id)) for record in batch.records]
    caps = fleet.config.transcripts.transcript_caps()
    result = ingest.ingest(runner_id, records, caps=caps if fleet.live_settings else None)
    return transcripts_api.to_ack(runner_id, result)


@router.get("/chunks/{chunk_id}/transcript-segments", response_model=LeaseTranscriptView)
@inject_sync
def get_lease_transcript_segments(
    chunk_id: str,
    node_id: str,
    epoch: int,
    transcripts: FromDishka[IReadTranscriptSegments],
    principal: Annotated[RunnerPrincipal, Depends(require_runner_principal)],
) -> LeaseTranscriptView:
    """A runner's read-back of its own shipped segments — every
    accepted record across every spawn generation under a lease's ``(chunk_id, node_id,
    epoch)``, confined against the ``runner_id`` already on those rows."""
    try:
        owner = transcripts.runner_id_for_lease(chunk_id, node_id, epoch)
    except RuntimeError as exc:
        # A violated fencing-epoch invariant: an integrity bug elsewhere, never a caller
        # error, and undeclared by the seam — logged with context, then a definite 500.
        _log.error(
            "lease-transcript fencing invariant violated",
            chunk_id=chunk_id,
            node_id=node_id,
            epoch=epoch,
            error=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="lease segments in an inconsistent state"
        ) from exc
    _demand_lease_owner(principal, owner)
    records = transcripts.records_for_lease(chunk_id, node_id, epoch, principal.runner_id)
    return transcripts_api.lease_content_view(chunk_id, node_id, epoch, records)


@router.post(
    "/runners",
    response_model=RunnerRegistrationResponse,
    status_code=status.HTTP_201_CREATED,
)
@inject_sync
def register_runner(
    request: RunnerRegistrationRequest,
    http_request: Request,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
    registry: runners_api.Runners,
    service: runners_api.Fleet,
    hosts: runners_api.Hosts,
    projects: runners_api.Projects,
    executors: runners_api.Executors,
    events: runners_api.Events,
) -> object:
    """Register the calling runner — the one its bearer token names — with its workspace binding
    and the name it declares; idempotent.

    The hub never rejects a registration over its roster — it doubles as the heartbeat every tick,
    so the tenant it answers, named as the hub holds it now, carries a rename on the next tick. A
    body ``runner_id`` from an older runner is ignored. A retired runner is refused 403, a refused version 409, and a
    capability list repeating a harness id 422."""
    runner_id = fleet.caller_id()
    registration = registry.get_runner(runner_id)
    if registration is None:
        return problem_response(problems.runner_not_found_problem(runner_id, instance=http_request.url.path))
    capabilities = tuple(
        RunnerCapability(
            harness_id=c.harness_id,
            version=c.version,
            tiers=tuple(c.tiers),
            supported_models=tuple(c.supported_models),
            default=c.default,
            available=c.available,
        )
        for c in request.capabilities
    )
    subscriptions = (
        tuple(DeclaredSubscription(slug=d.slug, name=d.name, provider=d.provider) for d in request.subscriptions)
        if request.subscriptions is not None
        else None
    )
    try:
        registered = service.register(
            registration,
            request.workspace_id,
            name=request.name,
            env_capacity=request.env_capacity,
            public_url=request.url,
            redirect_uris=tuple(request.redirect_uris),
            capabilities=capabilities,
            shell_checks=request.shell_checks,
            subscriptions=subscriptions,
            gates=tuple(request.gates),
            projects=request.projects,
            bindings=(
                None
                if request.bindings is None
                else tuple(RunnerBinding(b.project, b.workspace_id) for b in request.bindings)
            ),
            subscription=request.subscription,
            agents=request.agents,
            declining=(
                None
                if request.declining is None
                else tuple(
                    RunnerDeclining(d.lever, d.detail, d.subscription, None if d.until is None else as_utc(d.until))
                    for d in request.declining
                )
            ),
            version=request.version,
        )
    except DuplicateCapabilityHarness as exc:
        return problem_response(problems.duplicate_capability_harness_problem(exc, instance=http_request.url.path))
    except RunnerVersionRefused as exc:
        if exc.changed:
            events.publish_runner_changed(runner_id, kind="registered", runner_name=registration.name)
        return problem_response(problems.runner_version_problem(exc, instance=http_request.url.path))
    if registered.changed:
        events.publish_runner_changed(runner_id, kind="registered", runner_name=registered.name)
    standing = runners_api.hosts_of(hosts, [registration])
    host = None if registration.host_id is None else standing.get(registration.host_id)
    flags = flag_bindings(registered.bindings, registered.subscription, host)
    response = RunnerRegistrationResponse(
        runner_id=runner_id,
        runner_name=registered.name,
        first_registration=registered.first,
        tenant_id=fleet.scope.tenant,
        tenant_name=fleet.tenant_name,
        projects=runners_api.served_views(
            registered.projects, runners_api.served_projects(projects, registered.projects)
        ),
        bindings=runners_api.binding_views(registered.bindings, flags),
        subscription=registered.subscription,
        subscription_unrostered=flags.subscription_unrostered,
        hub_version=registered.version.hub_version,
        window=VersionWindowView(floor=registered.version.floor, ceiling=registered.version.ceiling),
        unenforceable_gates=runners_api.unenforceable_views(
            request.gates, executors.executors_by_node_name() if request.gates else {}
        ),
    )
    return runner_old_form.registration_response(
        response, reported_version=registered.version.reported_version, agents=request.agents
    )


@router.post("/runners/{runner_id}/heartbeats", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
@inject_sync
def heartbeat_runner(
    runner_id: str,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
    service: runners_api.Fleet,
    events: runners_api.Events,
) -> Response:
    """Refresh the calling runner's liveness — the slow runner-level heartbeat. Returns 204; 403 when
    retired or when the path names another runner; 404 before its first registration."""
    fleet.assert_owns(runner_id)
    alive = service.heartbeat(runner_id)
    if not alive:
        raise ProblemHTTPException(partial(problems.runner_not_found_problem, runner_id))
    events.publish_runner_changed(runner_id, kind="heartbeat", runner_name=fleet.principal.runner_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/runners/{runner_id}/decisions", response_model=OpenDecisionsResponse)
@inject_sync
def list_runner_decisions(
    runner_id: str,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
    decision_reads: DecisionReads,
    runners: runners_api.Runners,
    projects: ProjectReads,
) -> OpenDecisionsResponse:
    """The calling runner's own open gate decisions — the unresolved ones its configuration imposed, whole rather than
    paged; 403 when the path names another runner."""
    fleet.assert_owns(runner_id)
    rows = decision_reads.list_open_decisions(imposed_by_runner_id=runner_id)
    runner_names = runners.names_for([runner_id]) if rows else {}
    labels = ProjectLabels.read(projects, (d.project_id for d in rows))
    return OpenDecisionsResponse(
        decisions=[to_decision_view(d, runner_names, labels.fields(d.project_id)) for d in rows]
    )


@router.get("/runners/{runner_id}", response_model=RunnerView)
@inject_sync
def get_runner(
    runner_id: str,
    fleet: Annotated[FleetRequest, Depends(FleetRequest.of)],
    registry: runners_api.Runners,
    service: runners_api.Fleet,
    clock: runners_api.Clock,
    projects: runners_api.Projects,
    hosts: runners_api.Hosts,
    usage_stale: runners_api.UsageStale,
) -> object:
    """The calling runner's own declarative state — its pull read; 403 when retired or when the path
    names another runner, 409 before its first registration."""
    fleet.assert_owns(runner_id)
    registration = registry.get_runner(runner_id)
    if registration is None:
        raise ProblemHTTPException(partial(problems.runner_not_found_problem, runner_id))
    try:
        registration.refuse_if_never_connected()
    except RunnerNeverConnected as exc:
        raise ProblemHTTPException(partial(problems.runner_not_registered_problem, exc)) from exc
    view = runners_api.runner_view(
        service.own_liveness(registration),
        now=clock.now(),
        stale_after=usage_stale.threshold(),
        projects=runners_api.served_projects(projects, registration.served),
        hosts=runners_api.hosts_of(hosts, [registration]),
    )
    return runner_old_form.runner_view_response(view, registration)
