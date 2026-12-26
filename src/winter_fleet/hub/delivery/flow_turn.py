"""A turn's task: build the visit, drive its action's pass on the :class:`ActionLoop`, write each effect it hands over,
and route its answer in the transaction that ends the turn.

Every store call runs through ``asyncio.to_thread``. The build is bounded on its own and the pass by its caller's
deadline; either ends the turn ``cut-off``, routing nothing. A turn whose end cannot be written is left to the driver's
sweep."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import Protocol

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.event_log import EVENT_LOG_SEVERITY, EventLogKind
from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.attributes import annotate
from winter_fleet.foundation.platform_tracing.tracer import IPlatformTracer
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.trace_ids import DerivedContext, SpanRole, StepKey
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.delivery.action_pass import ActionPassDriver, PassBound, PassRun
from winter_fleet.hub.delivery.action_registry import HubActions
from winter_fleet.hub.delivery.actions.base import IHubAction
from winter_fleet.hub.delivery.actions.forge_auth import credential_kind, forge_auth_escalation
from winter_fleet.hub.delivery.actions.landing.findings import DeliveryCause, unrouted_findings
from winter_fleet.hub.delivery.flow_changes import FlowAnnouncer
from winter_fleet.hub.delivery.hub_node import HUB_LOG_PREFIX, BouncedAction, HubNodeRouter
from winter_fleet.hub.domain.actions.check_observations import timeout_observation
from winter_fleet.hub.domain.actions.effects import (
    ActionEscalation,
    Effect,
    EffectResult,
    EffectStatus,
    LandingRecord,
    Marker,
    MissingCapability,
    Pass,
    RecordGardenDelivery,
    RecordReviewFindings,
)
from winter_fleet.hub.domain.actions.requirements import ACTION_REQUIREMENTS, Requirement
from winter_fleet.hub.domain.actions.visit import (
    Visit,
    VisitChunk,
    VisitNode,
    VisitRefusal,
    resolve_visit,
    unlanded_repos,
)
from winter_fleet.hub.domain.chunk.event_log import EventLogService, close_skipped_events
from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, decide_close_enqueue
from winter_fleet.hub.domain.chunk.no_code import finished_repos
from winter_fleet.hub.domain.chunk.ports.artifacts import HubArtifactWrite, IWriteChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.events import IEventLogPublisher
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.terminal import terminal_under_lock
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.credentials import CredentialUnavailable
from winter_fleet.hub.domain.config.forges import ConfiguredForge, IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import (
    IReadRepositoryRecordRepository,
    RepositoryId,
    RepositoryResolution,
    ResolvedRepository,
)
from winter_fleet.hub.domain.delivery.flows import (
    TURN_CUT_OFF,
    TURN_SUPERSEDED,
    FlowLanding,
    PollPolicy,
    Submission,
    Turn,
    TurnEvent,
    held_resources,
    is_stuck,
    may_pass,
    resources_moved,
    stamp_terms,
    withdrawal_for,
)
from winter_fleet.hub.domain.delivery.landing_projects import read_landing_project
from winter_fleet.hub.domain.delivery.node_defaults import LiveNodeDefaults
from winter_fleet.hub.domain.delivery.ports.flows import IFlowChangePublisher, IWriteFlows
from winter_fleet.hub.domain.garden.delivery.materialize import DeliveryOutcome
from winter_fleet.hub.domain.garden.delivery.service import GardenDeliveryRecorder
from winter_fleet.hub.domain.garden.delivery.validation import GardenDeliveryRejected
from winter_fleet.hub.domain.garden.review.materialize import ReviewFindingsOutcome
from winter_fleet.hub.domain.garden.review.service import ReviewFindingsRecorder
from winter_fleet.hub.domain.garden.review.validation import ReviewFindingsRejected
from winter_fleet.hub.domain.garden.run_context import IReadRunContextRepository
from winter_fleet.hub.domain.graph.actions import LAND, ActionSpec
from winter_fleet.hub.domain.graph.model import HUB_DEFAULT_FAILURE_CHOICE, Graph, IReadManyGraphs, Node
from winter_fleet.hub.domain.kernel.forge_refusals import sanitize_forge_text
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction
from winter_fleet.hub.domain.observability.tracing.platform import ACTION_CHOICE, ACTION_NAME, ACTION_PASS_SPAN
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.domain.projects.targets import ChunkTargets, TargetChunk, branches
from winter_fleet.hub.forge.auth import ForgeAuthorization
from winter_fleet.hub.forge.budget import ForgePriority
from winter_fleet.hub.forge.landing import ForgeAuthRefused, ForgeUnavailable, RepositoryForge
from winter_fleet.hub.forge.registry import ForgeRegistry, TurnCutOff
from winter_fleet.hub.settings.pass_config import bind_pass_config
from winter_fleet.hub.tenancy import TenantClosed, UnknownTenant
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry

#: How long a turn's visit build may run, on the turn's clock, before the turn is cut off.
BUILD_BOUND_SECONDS = 60.0

# Fires after the landing record call returns, including replay or refusal, before write_effect returns.
_CP_CLOSE_AFTER_ENQUEUE_BEFORE_DRAIN = crashpoint(
    "close.after-enqueue.before-drain",
    "the landing record call returned, including on replay or refusal; an independent sweep may have drained intents",
)
_CP_FLOW_AFTER_POLL_BEFORE_TURN_END = crashpoint(
    "flow.after-poll.before-turn-end",
    "a pending pass's poll row is written but uncommitted; the turn's end shares its transaction, so both roll back",
)
_EVENT_ACTION_OVERRAN: EventLogKind = "hub-action-overran"
_EVENT_TURN_INTERRUPTED: EventLogKind = "turn-interrupted"
_FLOW_LANDED: EventLogKind = "flow-landed"
_PENDING = FlowOutcome.PENDING.value
# Why a fenced write answers `fenced`; a landing record, written regardless, answers the reason alone.
_PAST_FENCE = "the chunk is terminal or has moved past this visit"
_FENCED_DETAIL = f"not recorded: {_PAST_FENCE}"

_log = get_logger("winter_fleet.hub.flow_turn")


def stuck_escalation(node: Node, *, stuck_after: int, deadline_seconds: float, build_bound: float) -> ActionEscalation:
    """The escalation of a visit to ``node`` whose last ``stuck_after`` turns were each cut off, at its
    ``deadline_seconds`` pass deadline or its ``build_bound`` build bound."""
    return ActionEscalation(
        EscalationCause.HUB_ACTION_STUCK,
        f"hub action `{node.action}` at node `{node.name}` was cut off on each of its last {stuck_after} turns, "
        f"at its {deadline_seconds:g}s pass deadline or its {build_bound:g}s build bound",
    )


class TurnEndRefused(Exception):
    """A turn's end found the turn already ended, or the turn let go; the writes beside it roll back."""


class _TargetUnavailable(Exception):
    """``target``'s credential or secret could not be read while checking what its forge offers."""

    def __init__(self, target: ResolvedRepository, cause: CredentialUnavailable) -> None:
        super().__init__(str(cause))
        self.target = target
        self.cause = cause


class _TargetRefused(Exception):
    """The forge refused the access ``target``'s authorization is built on while checking what its forge offers."""

    def __init__(self, target: ResolvedRepository, cause: ForgeAuthRefused) -> None:
        super().__init__(str(cause))
        self.target = target
        self.cause = cause


class _TargetSilent(Exception):
    """``target``'s forge gave no answer to build its authorization on while checking what its forge offers."""

    def __init__(self, target: ResolvedRepository, cause: ForgeUnavailable) -> None:
        super().__init__(str(cause))
        self.target = target
        self.cause = cause


class _TurnEnding:
    """The end of one turn, on whichever locked transaction routes its answer."""

    def __init__(
        self, flows: IWriteFlows, facts: IReadChunkFactsRepository, turn: Turn, submission: Submission, clock: IClock
    ) -> None:
        self._flows = flows
        self._facts = facts
        self._turn = turn
        self._submission = submission
        self._clock = clock
        self._abandoned = False
        #: The flow facts the newest end wrote. A routing that rolled back is retried or raises, so the facts a turn
        #: that returned normally holds here are the ones its committed end wrote.
        self.written: tuple[FlowFactWritten, ...] = ()

    def abandon(self) -> None:
        """Let the turn go: whatever would still end it writes nothing."""
        self._abandoned = True

    def end(self, transaction: LockedTransaction, *, outcome: str, closure: str | None) -> None:
        self.end_with(transaction, outcome=outcome, closure=closure, event=None)

    def end_with(
        self, transaction: LockedTransaction, *, outcome: str, closure: str | None, event: TurnEvent | None
    ) -> None:
        """End the turn in ``transaction`` with ``event``; a ``None`` closure is what ``withdrawal_for`` answers under
        the lock (``bzh:transaction-participation``)."""
        if self._abandoned:
            raise TurnEndRefused(f"turn {self._turn.turn_id} was let go")
        if closure is None:
            closure = withdrawal_for(
                ChunkFacts.or_default(self._facts.load_facts(self._submission.chunk_id, transaction=transaction)),
                self._submission,
            )
        written = self._flows.end_turn(
            self._turn.turn_id,
            outcome=outcome,
            closure=closure,
            event=event,
            at=self._clock.now(),
            transaction=transaction,
        )
        if written is None:
            raise TurnEndRefused(f"turn {self._turn.turn_id} has already ended")
        self.written = written


@domain_model
@dataclass(frozen=True)
class _Visit:
    """Where a turn stands: the submission's chunk, its graph, and the node it is at."""

    chunk: Chunk
    graph: Graph
    node: Node
    epoch: int


@dataclass(frozen=True)
class _Ready:
    """A built visit, ready for its pass."""

    at: _Visit
    action: IHubAction
    visit: Visit
    forges: Mapping[RepositoryId, RepositoryForge]
    resolution: RepositoryResolution
    commits: list[dict[str, str]]
    bound: PassBound


class ITurnPublisher(IEventLogPublisher, IFlowChangePublisher, Protocol):
    """What a turn announces once its writes commit: the event rows and the flow facts they wrote."""


class TurnRunner:
    """One tenant's turns: each :meth:`take` answers for one turn the driver started."""

    def __init__(
        self,
        *,
        flows: IWriteFlows,
        facts: IReadChunkFactsRepository,
        record: IReadChunkRecordRepository,
        graphs: IReadManyGraphs,
        artifacts: IWriteChunkArtifactsRepository,
        transactions: IHubTransactions,
        router: HubNodeRouter,
        events: EventLogService,
        publisher: ITurnPublisher,
        flow_announcer: FlowAnnouncer,
        clock: IClock,
        repositories: IReadRepositoryRecordRepository,
        forge_records: IReadForgeRepository,
        links: IReadProjectLinks,
        targets: ChunkTargets,
        projects: IReadProjectRepository,
        actions: HubActions,
        passes: ActionPassDriver,
        forges: ForgeRegistry,
        review_findings: ReviewFindingsRecorder,
        garden_delivery: GardenDeliveryRecorder,
        run_context: IReadRunContextRepository,
        requirements: Mapping[str, Requirement] = ACTION_REQUIREMENTS,
        tenant_id: str | None = None,
        public_url: str | None = None,
        work_sources: IWorkSourceRegistry,
        tracer: IPlatformTracer,
        build_bound_seconds: float = BUILD_BOUND_SECONDS,
        pass_config: Callable[[], HubConfig] | None = None,
        node_defaults: LiveNodeDefaults,
    ) -> None:
        self._flows = flows
        self._facts = facts
        self._record = record
        self._graphs = graphs
        self._artifacts = artifacts
        self._transactions = transactions
        self._router = router
        self._events = events
        self._publisher = publisher
        self._flow_announcer = flow_announcer
        self._clock = clock
        self._repositories = repositories
        self._forge_records = forge_records
        self._links = links
        self._targets = targets
        self._projects = projects
        self._actions = actions
        self._passes = passes
        self._forges = forges
        self._review_findings = review_findings
        self._garden_delivery = garden_delivery
        self._run_context = run_context
        self._requirements = requirements
        self._tenant_id = tenant_id
        self._public_url = public_url
        self._work_sources = work_sources
        self._tracer = tracer
        self._build_bound = build_bound_seconds
        self._pass_config = pass_config
        self._node_defaults = node_defaults

    @property
    def router(self) -> HubNodeRouter:
        return self._router

    async def take(self, turn: Turn, submission: Submission) -> None:
        """Answer for ``turn`` until it ends — or, cancelled at shutdown, let it go without writing its end. The
        ``turn-ended`` and ``withdrawn`` facts its end wrote are announced once that end's transaction committed."""
        config = self._pass_config() if self._pass_config is not None else None
        with bind_pass_config(config) if config is not None else nullcontext():
            await self._take_bound(turn, submission)

    async def _take_bound(self, turn: Turn, submission: Submission) -> None:
        ending = _TurnEnding(self._flows, self._facts, turn, submission, self._clock)
        cut_off = TurnCutOff()
        try:
            await self._take(turn, submission, ending, cut_off)
            await asyncio.to_thread(self._flow_announcer.announce, ending.written)
        except asyncio.CancelledError:
            ending.abandon()
            cut_off.set()
            raise
        except TurnEndRefused as refused:
            _log.info("a turn's end was not written", turn_id=turn.turn_id, reason=str(refused))
        except (TenantClosed, UnknownTenant):
            _log.info("a turn's tenant closed; its turn is left to the teardown", turn_id=turn.turn_id)

    async def _take(self, turn: Turn, submission: Submission, ending: _TurnEnding, cut_off: TurnCutOff) -> None:
        building = asyncio.ensure_future(asyncio.to_thread(self._build_isolated, submission, ending, cut_off))
        building.add_done_callback(_settled)
        try:
            ready = await asyncio.wait_for(asyncio.shield(building), timeout=self._build_bound)
        except TimeoutError:
            ending.abandon()
            cut_off.set()
            await asyncio.to_thread(self._end_build_cut_off, turn, submission)
            return
        if ready is None:
            return
        run = await self._pass(turn, submission, ready, cut_off)
        if run.cut_off:
            assert run.bound is not None
            await asyncio.to_thread(self._end_cut_off, turn, submission, ready, run.bound.deadline_seconds())
            return
        await asyncio.to_thread(self._finish, ready, submission, run, ending)

    # --- the build -------------------------------------------------------------------------------------------------

    def _build_isolated(self, submission: Submission, ending: _TurnEnding, cut_off: TurnCutOff) -> _Ready | None:
        """The build, with any exception it raises routed ``failure`` carrying its traceback."""
        try:
            return self._build(submission, ending, cut_off)
        except (TurnEndRefused, TenantClosed, UnknownTenant):
            raise
        except Exception:
            self._fail_build(submission, ending, traceback.format_exc())
            return None

    def _build(self, submission: Submission, ending: _TurnEnding, cut_off: TurnCutOff) -> _Ready | None:
        """The visit, or ``None`` once the turn has ended without a pass: the visit no longer takes one, three
        cut-offs in a row, a refusal, resources moved under the submission, or a capability missing. Past the node's
        poll deadline the visit is marked as taking its final pass."""
        at = self._visit_of(submission)
        facts = self._facts.load_facts(submission.chunk_id)
        if at is None or facts is None or not may_pass(facts, submission):
            self._end(submission, ending, outcome=TURN_SUPERSEDED)
            return None
        chunk, node, epoch = at.chunk, at.node, at.epoch
        outcomes = self._flows.turn_outcomes(chunk.chunk_id, node_id=node.node_id, epoch=epoch)
        defaults = self._node_defaults.current()
        bound = self._passes.bound_of(defaults.action_timeout_of(node.action_timeout_seconds).total_seconds())
        stuck_after = defaults.stuck_after_of(node.stuck_after)
        if is_stuck(outcomes, stuck_after):
            self._router.escalate(chunk, self._stuck(node, stuck_after, bound), epoch=epoch, ending=ending)
            return None
        pending_since = facts.hub_node_pending_since(node_id=node.node_id, epoch=epoch)
        timeout = PollPolicy.of(node, defaults).timeout
        final_pass = pending_since is not None and self._clock.now() - pending_since >= timeout
        action = self._actions.action(node.action) if node.action is not None else None
        ci_reruns = defaults.ci_reruns_of(node.ci_reruns)
        return self.resolve(at, action, submission, ending, cut_off, bound, ci_reruns, final_pass, pending_since)

    def resolve(
        self,
        at: _Visit,
        action: IHubAction | None,
        submission: Submission,
        ending: _TurnEnding,
        cut_off: TurnCutOff,
        bound: PassBound,
        ci_reruns: int,
        final_pass: bool = False,
        pending_since: datetime | None = None,
    ) -> _Ready | None:
        chunk, graph, node, epoch = at.chunk, at.graph, at.node, at.epoch
        artifacts = self._artifacts.load_artifacts(chunk.chunk_id)
        project = read_landing_project(chunk.project_id, projects=self._projects, links=self._links)
        targets = self._targets.effective(TargetChunk(chunk.chunk_id, chunk.project_id))
        resolved = resolve_visit(
            artifacts,
            action=node.action,
            spec=action.spec if action is not None else None,
            project=project,
            minted_at=chunk.minted_at,
            repositories=self._repositories.list_all(include_retired=True),
            forges=self._forge_records.list_all(include_retired=True),
            branches=branches(targets),
            histories={key: target.history for key, target in targets.items()},
        )
        if isinstance(resolved, VisitRefusal):
            self._router.refuse(
                chunk,
                graph,
                node,
                epoch=epoch,
                step=resolved.step,
                detail=resolved.detail,
                resolution=resolved.resolution,
                ending=ending,
            )
            return None
        assert action is not None  # resolved, so its spec was found
        spec, git_commits = resolved.spec, resolved.git_commits
        resolution = stamp_terms(resolved.resolution, self._flows.terms_of(submission.submission_id), project.positions)
        finished = finished_repos(artifacts, artifacts, git_commits.payload(resolution.qualified, resolution))
        held = held_resources(resolution, finished, spec)
        if resources_moved(held, held_resources(resolution, frozenset(), spec), [f.resource for f in submission.flows]):
            self._end(submission, ending, outcome=TURN_SUPERSEDED, closure=TURN_SUPERSEDED)
            return None
        visit = Visit(
            chunk=VisitChunk(
                chunk_id=chunk.chunk_id,
                project_id=chunk.project_id,
                minted_at=chunk.minted_at,
                work_refs=tuple(chunk.work_refs),
            ),
            node=VisitNode(
                node_id=node.node_id,
                name=node.name,
                action=spec.name,
                action_args=MappingProxyType(dict(node.action_args)),
                expects_git_commits=graph.declares_git_commit,
                ci_reruns=ci_reruns,
            ),
            epoch=epoch,
            artifacts=tuple(artifacts),
            markers=tuple(row for row in artifacts if row.node_id == node.node_id and row.kind is ArtifactKind.ASSET),
            git_commits=git_commits,
            resolution=resolution,
            work_items=tuple(MappingProxyType(item) for item in self._resolve_work_items(chunk)),
            feature_title=self._resolve_feature_title(chunk),
            public_url=self._public_url,
            tenant_id=self._tenant_id,
            project=project,
            first_turn_at=self._first_turn_at(submission),
            now=self._clock.now(),
            final_pass=final_pass,
            pending_since=pending_since,
        )
        watch = visit.watched_repo() if spec.lands else None
        try:
            missing = self._missing_capability(spec.name, resolution, only=watch, narrowed=spec.lands)
        except _TargetUnavailable as unavailable:
            self._refuse_unavailable(at, ending, unavailable.target, unavailable.cause)
            return None
        except _TargetRefused as refused:
            self._refuse_auth(at, ending, resolution, refused.target, refused.cause)
            return None
        except _TargetSilent as silent:
            self._hold_silent(
                at, ending, silent.target, silent.cause, final_pass=final_pass, pending_since=pending_since
            )
            return None
        if missing is not None:
            target, capability = missing
            forge = resolution.forge_of(target)
            # Only an action that lands is handed the forge, so only its check read the credential.
            authorization = self._forges.authorization(RepositoryId(target.record)) if spec.lands else None
            self._router.escalate_capability_missing(
                chunk,
                node,
                target,
                MissingCapability(RepositoryId(target.record), (capability,)),
                f"repository {target.slug or target.record} on forge {forge.label} does not offer `{capability}`"
                f"{self._withheld_by(forge, capability, authorization)}, which `{spec.name}` requires",
                forge=forge,
                epoch=epoch,
                credential=authorization.credential_slug if authorization is not None else None,
                ending=ending,
            )
            return None
        forges: dict[RepositoryId, RepositoryForge] = {}
        if spec.lands:
            for target in resolution.targets:
                repository = RepositoryId(target.record)
                if watch is not None and repository != watch:
                    continue
                try:
                    forges[repository] = self._forges.repository_forge(
                        repository, cut_off=cut_off, priority=ForgePriority.LANDING
                    )
                except CredentialUnavailable as exc:
                    self._refuse_unavailable(at, ending, target, exc)
                    return None
                except ForgeAuthRefused as exc:
                    self._refuse_auth(at, ending, resolution, target, exc)
                    return None
                except ForgeUnavailable as exc:
                    self._hold_silent(at, ending, target, exc, final_pass=final_pass, pending_since=pending_since)
                    return None
        commits = [{k: v or "" for k, v in c.items()} for c in git_commits.payload(resolution.qualified, resolution)]
        return _Ready(at, action, visit, MappingProxyType(forges), resolution, commits, bound)

    def _first_turn_at(self, submission: Submission) -> datetime:
        """When the visit's first turn started; the visit is built inside a turn, so one has."""
        started = self._flows.first_turn_at(submission.chunk_id, node_id=submission.node_id, epoch=submission.epoch)
        assert started is not None, "a visit is built inside one of its turns"
        return started

    def _visit_of(self, submission: Submission) -> _Visit | None:
        chunk = self._record.get(submission.chunk_id)
        graph = self._graphs.get_many([chunk.graph_id]).get(chunk.graph_id) if chunk is not None else None
        node = graph.node_by_id(submission.node_id) if graph is not None else None
        if chunk is None or graph is None or node is None:
            return None
        return _Visit(chunk, graph, node, submission.epoch)

    def _missing_capability(
        self,
        action_name: str,
        resolution: RepositoryResolution,
        *,
        only: RepositoryId | None = None,
        narrowed: bool = False,
    ) -> tuple[ResolvedRepository, Capability] | None:
        """The first resolved repository whose forge lacks a capability ``action_name`` requires of it, and that
        capability; ``None`` when every forge offers what the action needs. Only an action ``narrowed`` to what each
        repository's credential can do — one that lands, and so is handed its forge — reads that credential; any other
        is checked against its forge's kind."""
        requirement = self._requirements.get(action_name)
        if requirement is None:
            return None
        for target in resolution.targets:
            if only is not None and target.record != only:
                continue
            try:
                forge = resolution.forge_of(target)
                offered = self._forges.offered(forge, RepositoryId(target.record) if narrowed else None)
            except CredentialUnavailable as exc:
                raise _TargetUnavailable(target, exc) from exc
            except ForgeAuthRefused as exc:
                raise _TargetRefused(target, exc) from exc
            except ForgeUnavailable as exc:
                raise _TargetSilent(target, exc) from exc
            missing = sorted(requirement(target) - offered)
            if missing:
                return target, missing[0]
        return None

    def _withheld_by(
        self,
        forge: ConfiguredForge,
        capability: Capability,
        authorization: ForgeAuthorization | None,
    ) -> str:
        """The clause naming the credential ``authorization`` acts as when it is what withholds ``capability`` —
        ``forge``'s kind offers it; empty when the kind itself does not."""
        if authorization is None or capability not in self._forges.offered(forge):
            return ""
        kind = credential_kind(authorization.binding, authorization.variant)
        return f" to credential {authorization.credential_slug} ({kind})"

    def _refuse_auth(
        self,
        at: _Visit,
        ending: _TurnEnding,
        resolution: RepositoryResolution,
        target: ResolvedRepository,
        cause: ForgeAuthRefused,
    ) -> None:
        """Escalate the visit ``forge-auth``: the forge refused the access ``target``'s authorization is built on, as
        it would refuse a call the pass made."""
        repo = resolution.qualified[resolution.targets.index(target)]
        escalation = forge_auth_escalation(
            cause,
            repo=repo,
            forge_label=resolution.forge_of(target).label,
            record=target,
            chunk_id=at.chunk.chunk_id,
            tenant_id=self._tenant_id,
            public_url=self._public_url,
        )
        assert escalation.auth is not None
        self._router.escalate_forge_auth(at.chunk, at.node, escalation, escalation.auth, epoch=at.epoch, ending=ending)

    def _hold_silent(
        self,
        at: _Visit,
        ending: _TurnEnding,
        target: ResolvedRepository,
        cause: ForgeUnavailable,
        *,
        final_pass: bool,
        pending_since: datetime | None,
    ) -> None:
        """Wait the visit ``pending``: ``target``'s forge did not answer, as a pass whose forge did not answer waits.
        A visit past its poll deadline times out instead, its findings naming the silent forge."""
        if final_pass:
            _log.info("a visit's forge did not answer its final build", repository=target.record, error=str(cause))
            detail = f"the forge did not answer the final build: {sanitize_forge_text(str(cause))}"
            findings = self._findings(at, DeliveryCause.FORGE_SILENT, detail, pending_since=pending_since)
            self._route_timeout(at.chunk, at.graph, at.node, epoch=at.epoch, ending=ending, findings=findings)
            return
        _log.info("a visit's forge did not answer its build; re-polling", repository=target.record, error=str(cause))
        self._router.record_wait(at.chunk, at.node, epoch=at.epoch, kind="pending", ending=ending)

    def _route_timeout(
        self, chunk: Chunk, graph: Graph, node: Node, *, epoch: int, ending: _TurnEnding, findings: str | None = None
    ) -> None:
        """Kick back a visit past its poll deadline with ``findings`` its action did not write — or, a revision still
        without a check, escalate it."""
        markers = tuple(self._artifacts.load_artifacts(chunk.chunk_id)) if node.action == "land" else ()
        missing = timeout_observation(markers, node.node_id, epoch)
        if missing is not None:
            self._router.escalate(chunk, missing, epoch=epoch, ending=ending)
        else:
            self._router.route_pending_timeout(chunk, graph, node, epoch=epoch, ending=ending, findings=findings)

    def _refuse_unavailable(
        self, at: _Visit, ending: _TurnEnding, target: ResolvedRepository, cause: CredentialUnavailable
    ) -> None:
        """Refuse the visit: ``target`` acts with a credential or secret that is unknown or retired."""
        detail = f"repository {target.slug}: {cause}"
        step = "repository-secret-unavailable"
        findings = self._findings(at, DeliveryCause.CREDENTIAL, f"{step}: {sanitize_forge_text(detail)}")
        self._router.refuse(
            at.chunk, at.graph, at.node, epoch=at.epoch, step=step, detail=detail, ending=ending, findings=findings
        )

    def _findings(
        self, at: _Visit, cause: DeliveryCause, detail: str, *, pending_since: datetime | None = None
    ) -> str | None:
        """The ``delivery-findings`` of a landing visit the turn ends without its action writing them — ``cause`` and
        ``detail`` for each unlanded repository, opening with the wait when ``pending_since`` marks a timed-out
        visit; ``None`` at any other node."""
        if at.node.action != LAND.name:
            return None
        artifacts = tuple(self._artifacts.load_artifacts(at.chunk.chunk_id))
        repos = unlanded_repos(artifacts)
        waited = self._clock.now() - pending_since if pending_since is not None else None
        return unrouted_findings(
            repos, cause, detail, markers=artifacts, waited=waited, timed_out=pending_since is not None
        )

    def _stuck(self, node: Node, stuck_after: int, bound: PassBound) -> ActionEscalation:
        return stuck_escalation(
            node,
            stuck_after=stuck_after,
            deadline_seconds=bound.deadline_seconds(),
            build_bound=self._build_bound,
        )

    def _fail_build(self, submission: Submission, ending: _TurnEnding, log: str) -> None:
        """A build that raised routes ``failure``, its traceback the ``hub-log.<action>`` artifact."""
        at = self._visit_of(submission)
        if at is None:
            self._end(submission, ending, outcome=TURN_SUPERSEDED)
            return
        written = self._record_hub_artifact(
            at.chunk, at.node, at.epoch, name=f"{HUB_LOG_PREFIX}{at.node.action or 'build'}", content=log
        )
        self._events.publish(*close_skipped_events(written.close_skipped, chunk=at.chunk))
        findings = self._findings(at, DeliveryCause.LAND_ERROR, _raised("the build", log, at.node.action or "build"))
        self._router.route(
            at.chunk,
            at.graph,
            at.node,
            epoch=at.epoch,
            choice=HUB_DEFAULT_FAILURE_CHOICE,
            ending=ending,
            findings=findings,
        )

    # --- the pass --------------------------------------------------------------------------------------------------

    async def _pass(self, turn: Turn, submission: Submission, ready: _Ready, cut_off: TurnCutOff) -> PassRun:
        chunk, node, epoch = ready.at.chunk, ready.at.node, ready.at.epoch
        hub_exec = DerivedContext.of(StepKey.attempt(chunk.chunk_id, epoch + 1), SpanRole.HUB_EXEC, turn.turn_id)
        write = partial(self.write_effect, chunk, node, epoch, submission)
        with self._tracer.under(hub_exec), self._tracer.child(ACTION_PASS_SPAN, {ACTION_NAME: ready.action.spec.name}):
            run = await self._passes.drive(
                ready.action, ready.visit, ready.forges, write, bound=ready.bound, cut_off=cut_off.set
            )
            annotate({ACTION_CHOICE: _choice_of(run, ready.action.spec, node) or ""})
        return run

    def write_effect(
        self, chunk: Chunk, node: Node, epoch: int, submission: Submission, effect: Effect
    ) -> EffectResult:
        """Make one effect a pass recorded durable, answering how the hub took it."""
        match effect:
            case Marker(name=name, content=content):
                written = self._record_hub_artifact(chunk, node, epoch, name=name, content=content)
                self._events.publish(*close_skipped_events(written.close_skipped, chunk=chunk))
                if written.wrote or self._artifacts.has_hub_artifact(
                    chunk.chunk_id, node_id=node.node_id, epoch=epoch, name=name
                ):
                    return EffectResult(EffectStatus.RECORDED)
                return EffectResult(EffectStatus.FENCED, _FENCED_DETAIL)
            case LandingRecord(repository=repository, repo=repo, revision=revision):
                refused = self._record_landing(chunk, node, epoch, submission, repository, repo, revision)
                _CP_CLOSE_AFTER_ENQUEUE_BEFORE_DRAIN.reached()
                if refused:
                    return EffectResult(EffectStatus.FENCED, _PAST_FENCE)
                return EffectResult(EffectStatus.RECORDED)
            case RecordReviewFindings():
                try:
                    findings = self._review_findings.record(chunk=chunk, node=node, epoch=epoch)
                except ReviewFindingsRejected as exc:
                    return EffectResult(EffectStatus.INVALID, str(exc))
                if findings is ReviewFindingsOutcome.FENCED:
                    return EffectResult(EffectStatus.FENCED, _FENCED_DETAIL)
                return EffectResult(EffectStatus.RECORDED)
            case RecordGardenDelivery(delta=delta, proposals=proposals):
                run = self._run_context.for_chunk(chunk)
                if run is None:
                    return EffectResult(EffectStatus.INVALID, f"no run context for chunk {chunk.chunk_id}")
                try:
                    delivered = self._garden_delivery.record(
                        chunk=chunk, node=node, epoch=epoch, run=run, delta_names=delta, proposal_names=proposals
                    )
                except GardenDeliveryRejected as exc:
                    return EffectResult(EffectStatus.INVALID, str(exc), refused=exc.fault.value)
                if delivered is DeliveryOutcome.FENCED:
                    return EffectResult(EffectStatus.FENCED, _FENCED_DETAIL)
                return EffectResult(EffectStatus.RECORDED)
            case _:
                raise TypeError(f"no writer for the effect {effect!r}")

    def _record_landing(
        self,
        chunk: Chunk,
        node: Node,
        epoch: int,
        submission: Submission,
        repository: str,
        repo: str,
        revision: str,
    ) -> bool:
        """The merge on the flow of ``repository`` — its ``landed`` fact and ``flow-landed`` event with it, published
        once committed — or, for a repository the submission holds no flow of, on the chunk alone."""
        flow = next((f for f in submission.flows if f.repository_id == repository), None)
        at = self._clock.now()
        close_decision = decide_close_enqueue(
            chunk.work_refs, lambda source: self._work_sources.closer(source) is not None
        )
        if flow is None:
            with self._transactions.begin() as unit:
                locked = unit.lock_chunks([chunk.chunk_id])
                landed = self._artifacts.record_landing(
                    chunk.chunk_id,
                    node_id=node.node_id,
                    node_name=node.name,
                    epoch=epoch,
                    admission=EpochAdmission.AT_OR_ABOVE,
                    terminal=terminal_under_lock(self._facts, chunk.chunk_id, transaction=locked),
                    repo=repo,
                    revision=revision,
                    repository_id=repository,
                    at=at,
                    close_decision=close_decision,
                    transaction=locked,
                )
            self._events.publish(*close_skipped_events(landed.close_skipped, chunk=chunk))
            return landed.refused
        landing = FlowLanding.of(flow, submission, project_id=chunk.project_id, node_name=node.name, revision=revision)
        with self._transactions.begin() as unit:
            locked = unit.lock_chunks([landing.chunk_id])
            written = self._flows.record_landing(
                landing,
                node_id=node.node_id,
                node_name=node.name,
                epoch=epoch,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=terminal_under_lock(self._facts, landing.chunk_id, transaction=locked),
                repo=repo,
                revision=revision,
                at=at,
                close_decision=close_decision,
                transaction=locked,
            )
        self._events.publish(*close_skipped_events(written.close_skipped, chunk=chunk))
        self._flow_announcer.announce(written.written)
        if written.event_id is not None:
            self._publisher.publish_event_logged(
                severity=EVENT_LOG_SEVERITY[_FLOW_LANDED],
                kind=_FLOW_LANDED,
                chunk_id=chunk.chunk_id,
                runner_id=None,
                key=f"event_log:{written.event_id}",
                project_id=chunk.project_id,
            )
        return written.refused

    # --- the end ---------------------------------------------------------------------------------------------------

    def _finish(self, ready: _Ready, submission: Submission, run: PassRun, ending: _TurnEnding) -> None:
        """Route what the pass answered, ending the turn with it."""
        chunk, graph, node, epoch = ready.at.chunk, ready.at.graph, ready.at.node, ready.at.epoch
        spec = ready.action.spec
        answer = self._answer(chunk, node, spec, run, epoch=epoch, final_pass=ready.visit.final_pass)
        timed_out = ready.visit.times_out(answer)
        # A hub artifact keeps its first write per epoch, so the log is left for the pass that ends the visit.
        ends_visit = ready.visit.ends_with(answer)
        if timed_out:
            answer = replace(answer, log=(*answer.log, "the poll timeout ended the visit"))
        log_artifact = self._record_pass_log(chunk, node, spec.name, answer, epoch=epoch) if ends_visit else None
        if answer.escalation is not None:
            self._escalate_pass(chunk, node, ready, answer.escalation, epoch=epoch, ending=ending)
        elif timed_out:
            findings = (
                self._findings(
                    ready.at,
                    DeliveryCause.LAND_ERROR,
                    f"`{spec.name}` overran its final pass bound; no check state was read",
                    pending_since=ready.visit.pending_since,
                )
                if run.overran
                else None
            )
            self._route_timeout(chunk, graph, node, epoch=epoch, ending=ending, findings=findings)
        elif answer.waits():
            self._router.record_wait(
                chunk,
                node,
                epoch=epoch,
                kind="awaiting-merge" if answer.choice == "awaiting-merge" else "pending",
                next_poll_at=answer.next_poll_at,
                ending=ending,
                reached=_CP_FLOW_AFTER_POLL_BEFORE_TURN_END.reached,
            )
        else:
            choice = answer.choice or HUB_DEFAULT_FAILURE_CHOICE
            bounced = BouncedAction(name=spec.name, choice=choice, log_artifact=log_artifact)
            findings = (
                self._findings(ready.at, DeliveryCause.LAND_ERROR, _raised("the pass", run.traceback, spec.name))
                if run.traceback is not None
                else None
            )
            self._router.route(
                chunk,
                graph,
                node,
                epoch=epoch,
                choice=choice,
                commits=ready.commits,
                action=bounced,
                ending=ending,
                findings=findings,
            )

    def _escalate_pass(
        self, chunk: Chunk, node: Node, ready: _Ready, escalation: ActionEscalation, *, epoch: int, ending: _TurnEnding
    ) -> None:
        """Route a pass's escalation; one that carries a missing-capability reason is announced, resolved against the
        visit's captured targets. An identity none of them match still reaches a person, unannounced. One that
        carries a forge-auth reason is announced once it takes."""
        if escalation.auth is not None:
            self._router.escalate_forge_auth(chunk, node, escalation, escalation.auth, epoch=epoch, ending=ending)
            return
        reason = escalation.missing
        target = (
            next((t for t in ready.resolution.targets if t.record == reason.repository), None)
            if reason is not None
            else None
        )
        if reason is None or target is None:
            self._router.escalate(chunk, escalation, epoch=epoch, ending=ending)
            return
        try:
            credential = self._forges.authorization(reason.repository).credential_slug
        except (CredentialUnavailable, ForgeAuthRefused, ForgeUnavailable):
            # The credential changed or its forge refused or missed a rebuild since the visit was built; the
            # escalation still reaches a person, just without naming one.
            credential = None
        self._router.escalate_capability_missing(
            chunk,
            node,
            target,
            reason,
            escalation.detail,
            forge=ready.resolution.forge_of(target),
            epoch=epoch,
            credential=credential,
            ending=ending,
        )

    def _end_cut_off(self, turn: Turn, submission: Submission, ready: _Ready, bound: float) -> None:
        """A pass let go at its deadline ends its turn ``cut-off`` with its ``hub-action-overran`` event, routing
        nothing: the submission keeps its place."""
        node, spec = ready.at.node, ready.action.spec
        event = TurnEvent(
            kind=_EVENT_ACTION_OVERRAN,
            chunk_id=submission.chunk_id,
            node_name=node.name,
            message=f"hub action `{spec.name}` was cut off at its {bound:g}s deadline at node `{node.name}`",
            detail={"action": spec.name, "epoch": submission.epoch, "bound_seconds": bound, "turn_id": turn.turn_id},
        )
        self._end_unrouted(turn, submission, event)

    def _end_build_cut_off(self, turn: Turn, submission: Submission) -> None:
        event = TurnEvent(
            kind=_EVENT_TURN_INTERRUPTED,
            chunk_id=submission.chunk_id,
            node_name=None,
            message=f"turn {turn.turn_id} was cut off: building its visit ran past {self._build_bound:g}s",
            detail={"turn_id": turn.turn_id, "submission_id": submission.submission_id, "bound": self._build_bound},
        )
        self._end_unrouted(turn, submission, event)

    def _end_unrouted(self, turn: Turn, submission: Submission, event: TurnEvent) -> None:
        ending = _TurnEnding(self._flows, self._facts, turn, submission, self._clock)
        try:
            with self._transactions.begin() as unit:
                transaction = unit.lock_chunks([submission.chunk_id])
                ending.end_with(transaction, outcome=TURN_CUT_OFF, closure=None, event=event)
        except TurnEndRefused:
            return
        self._flow_announcer.announce(ending.written)

    def _end(self, submission: Submission, ending: _TurnEnding, *, outcome: str, closure: str | None = None) -> None:
        with self._transactions.begin() as unit:
            ending.end(unit.lock_chunks([submission.chunk_id]), outcome=outcome, closure=closure)

    def _answer(
        self, chunk: Chunk, node: Node, spec: ActionSpec, run: PassRun, *, epoch: int, final_pass: bool
    ) -> Pass:
        """What a pass that ended as ``run`` answers: its own answer; an overrun waits where the action can and fails
        where it cannot; an escaping exception fails, its traceback the pass's log."""
        if run.answer is not None:
            return run.answer
        if run.traceback is not None:
            return Pass(choice=HUB_DEFAULT_FAILURE_CHOICE, log=(run.traceback,))
        self._events.record(
            kind=_EVENT_ACTION_OVERRAN,
            runner_id=None,
            chunk_id=chunk.chunk_id,
            project_id=chunk.project_id,
            lease_id=None,
            node_name=node.name,
            message=f"hub action `{spec.name}` overran its pass bound at node `{node.name}`",
            detail={"action": spec.name, "epoch": epoch},
            at=self._clock.now(),
        )
        if spec.can_wait_for(node.action_args):
            unread = (f"`{spec.name}` overran its final pass bound; no check state was read",)
            return Pass(choice=_PENDING, log=unread if final_pass else ())
        return Pass(choice=HUB_DEFAULT_FAILURE_CHOICE, log=(f"`{spec.name}` overran its pass bound",))

    def _record_pass_log(self, chunk: Chunk, node: Node, action_name: str, answer: Pass, *, epoch: int) -> str | None:
        """The pass's log lines as its ``hub-log.<action>`` artifact, when it has any; the artifact's name, or
        ``None`` when the pass logged nothing."""
        if not answer.log:
            return None
        name = f"{HUB_LOG_PREFIX}{action_name}"
        written = self._record_hub_artifact(chunk, node, epoch, name=name, content="\n".join(answer.log) + "\n")
        self._events.publish(*close_skipped_events(written.close_skipped, chunk=chunk))
        return name

    def _record_hub_artifact(
        self, chunk: Chunk, node: Node, epoch: int, *, name: str, content: str
    ) -> HubArtifactWrite:
        """One hub artifact for ``(chunk, node, epoch)``, in a short unit of its own that locks the chunk
        (``bzh:short-locked-unit``)."""
        close_decision = decide_close_enqueue(
            chunk.work_refs, lambda source: self._work_sources.closer(source) is not None
        )
        with self._transactions.begin() as unit:
            locked = unit.lock_chunks([chunk.chunk_id])
            return self._artifacts.record_hub_artifact(
                chunk.chunk_id,
                node_id=node.node_id,
                node_name=node.name,
                epoch=epoch,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=terminal_under_lock(self._facts, chunk.chunk_id, transaction=locked),
                name=name,
                content=content,
                at=self._clock.now(),
                close_decision=close_decision,
                transaction=locked,
            )

    def _resolve_feature_title(self, chunk: Chunk) -> str | None:
        """The chunk's prose feature title — the FIRST ``work_ref``'s work item title, best-effort. A read failure or
        a missing pointer or title degrades to ``None`` rather than breaking delivery."""
        pointer = chunk.originating_ref()
        if pointer is None:
            return None
        source = self._work_sources.get(pointer.source)
        if source is None:
            return None
        try:
            title = source.fetch(pointer).title
        except Exception:  # a forge read failing must never break delivery — degrade to no title
            return None
        return title or None

    def _resolve_work_items(self, chunk: Chunk) -> tuple[dict[str, str | None], ...]:
        """One ``{label, reference}`` per ``work_ref``, with no forge read; ``reference`` is ``None`` off-forge."""
        items: list[dict[str, str | None]] = []
        for pointer in chunk.work_refs:
            source = self._work_sources.get(pointer.source)
            label = self._work_sources.label(pointer)
            items.append(
                {
                    "label": label,
                    "reference": source.forge_reference(pointer) if source is not None else None,
                }
            )
        return tuple(items)


def _raised(what: str, log: str, action: str) -> str:
    """A section's account of ``what`` raising: the exception's last line, sanitized, and where its traceback is."""
    last = next((line for line in reversed(log.splitlines()) if line.strip()), "an exception")
    return f"{what} raised {sanitize_forge_text(last)}; its traceback is in {HUB_LOG_PREFIX}{action}"


def _choice_of(run: PassRun, spec: ActionSpec, node: Node) -> str | None:
    """The choice ``run`` answers, without recording anything — what the pass's span names."""
    if run.answer is not None:
        return run.answer.choice
    if run.traceback is not None or not spec.can_wait_for(node.action_args):
        return HUB_DEFAULT_FAILURE_CHOICE
    return _PENDING


def _settled(done: asyncio.Future[_Ready | None]) -> None:
    """Retrieve a build's outcome, so one let go at its bound or at shutdown raises into nobody's log."""
    if not done.cancelled():
        done.exception()
