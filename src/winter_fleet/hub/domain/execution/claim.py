"""Route claim — how a runner takes work.

The hub accepts **exactly one** claim per chunk, and
the winning claim's result carries the chunk's first node envelope. A runner marked
``hub_paused`` is refused before the race is run, and only for new claims.
The load-facts → check-live-route → record-route sequence is an atomic CAS."""

from __future__ import annotations

import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.claim_denials import ClaimDenialReason
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.runner_version import VersionRefusalReason
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    ChunkVerb,
    DependencyEdge,
    WorkRefLabel,
    holds_claim,
    verb_legal_from,
)
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.execution.completion import NextStep, NextStepKind
from winter_fleet.hub.domain.execution.eligibility import EligibilityCheck, compatible_shell_holder, requires_shell
from winter_fleet.hub.domain.execution.envelope import Envelope
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository, Node
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction
from winter_fleet.hub.domain.projects.targets import ChunkTargetCapture, TargetChunk
from winter_fleet.hub.domain.runners.bindings import WorkEligibility
from winter_fleet.hub.domain.runners.host import Host, IReadHostRegistry
from winter_fleet.hub.domain.runners.registration import (
    ClaimBar,
    IReadRunnerRegistry,
    RetiredRunnerGuard,
    RunnerRegistration,
)
from winter_fleet.hub.domain.runners.route import Route

#: `secrets.token_urlsafe` byte count for the route capability token (43 URL-safe chars).
_ROUTE_TOKEN_BYTES = 32

# Crash point (``bzh:crash-point-registry``): route durable, plaintext not yet delivered.
_CP_CLAIM_AFTER_PERSIST_BEFORE_RESPONSE = crashpoint(
    "claim.after-persist.before-response",
    "the route + its route_token_minted fact are durable; the plaintext has not yet reached the runner",
)


class ClaimConflict(Exception):
    """The chunk already has a live route — this claim lost the race."""

    def __init__(self, *, held_by_runner_id: str) -> None:
        super().__init__(f"chunk already claimed by runner {held_by_runner_id}")
        self.held_by_runner_id = held_by_runner_id


class ClaimDeniedPaused(Exception):
    """The claiming runner is paused at the hub registry — refused before any race.

    Distinct from :class:`ClaimConflict`: this runner did not lose to another claimant,
    it was never eligible to claim in the first place."""

    def __init__(self, *, runner_id: str) -> None:
        super().__init__(f"runner {runner_id} is paused at the hub")
        self.runner_id = runner_id


class ClaimDeniedUnregistered(Exception):
    """The claiming runner has never registered at the hub — added but never connected — refused
    before any race, in the runner-refusal shape of :class:`ClaimDeniedPaused`. Neither runner brake
    nor its capabilities can be judged without a registration."""

    def __init__(self, *, runner_id: str) -> None:
        super().__init__(f"runner {runner_id} is not registered at the hub")
        self.runner_id = runner_id


class ClaimDeniedVersionRefused(Exception):
    """The window refused the claiming runner's latest registration — refused before any race."""

    def __init__(self, *, runner_id: str, reason: VersionRefusalReason, version: str | None) -> None:
        reported = "no version" if version is None else f"version {version}"
        super().__init__(f"runner {runner_id} reporting {reported} is refused by the hub's window: {reason.value}")
        self.runner_id = runner_id
        self.reason = reason


class ClaimDeniedTerminal(Exception):
    """The chunk is already terminal ({done, stopped}) — refused before the race,
    mirroring :class:`ClaimDeniedPaused`'s shape: this is not a race loss, the chunk
    can never be claimed again. Status is re-derived fresh under the claim lock."""

    def __init__(self, *, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(f"chunk {chunk_id} is {status.value}, not claimable")
        self.chunk_id = chunk_id
        self.status = status


class ClaimDeniedDependency(Exception):
    """The chunk stands on a prerequisite not yet ``done``, mirroring
    :class:`ClaimDeniedTerminal`'s shape and re-derived under the claim lock. Names the one
    unmet edge found, earliest-declared first."""

    def __init__(self, *, chunk_id: str, prerequisite_chunk_id: str) -> None:
        super().__init__(f"chunk {chunk_id} depends on unmet prerequisite {prerequisite_chunk_id}")
        self.chunk_id = chunk_id
        self.prerequisite_chunk_id = prerequisite_chunk_id


class ClaimDeniedIncompatible(Exception):
    """The claiming runner cannot take the chunk, for ``reason`` (:class:`ClaimDenialReason`) — refused outright,
    mirroring :class:`ClaimDeniedDependency`'s shape. A ``project`` and a ``binding`` refusal carry the chunk's
    ``project_id``; a ``binding`` one is judged by :class:`WorkEligibility`."""

    def __init__(
        self,
        *,
        chunk_id: str,
        runner_id: str,
        reason: ClaimDenialReason = ClaimDenialReason.CAPABILITY,
        project_id: str | None = None,
    ) -> None:
        if reason is ClaimDenialReason.PROJECT:
            message = f"runner {runner_id} does not serve project {project_id} of chunk {chunk_id}"
        elif reason is ClaimDenialReason.BINDING:
            message = f"runner {runner_id} is not admitted to project {project_id} of chunk {chunk_id} here"
        elif reason is ClaimDenialReason.TARGETS:
            message = f"runner {runner_id} prepared chunk {chunk_id} at repository targets that are not the chunk's"
        elif reason is ClaimDenialReason.ENVIRONMENT:
            message = f"runner {runner_id} cannot satisfy chunk {chunk_id}'s environment demand"
        else:
            message = f"runner {runner_id}'s capabilities no longer satisfy chunk {chunk_id}"
        super().__init__(message)
        self.chunk_id = chunk_id
        self.runner_id = runner_id
        self.reason = reason
        self.project_id = project_id


class ClaimDeniedNotReady(Exception):
    """The chunk is not ``ready`` — never promoted, paused while unclaimed, or parked on a human
    with no live route — so the hub grants it to no runner. Distinct from
    :class:`ClaimDeniedPaused`, which refuses the *runner*, and from :class:`ClaimConflict`,
    which a held route answers first."""

    def __init__(self, *, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(f"chunk {chunk_id} is {status.value}, not ready to claim")
        self.chunk_id = chunk_id
        self.status = status


class RekeyDeniedTerminal(Exception):
    """The live route sits on an ended chunk, where it confers no tenure — no token is minted."""

    def __init__(self, *, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(f"chunk {chunk_id} is {status.value}, its route confers no tenure")
        self.chunk_id = chunk_id
        self.status = status


class RekeyDeniedNotHolder(Exception):
    """The caller no longer holds the chunk's route — it was released, or another runner claimed it,
    after the caller was admitted — so no token is minted. ``holder`` is the route's current runner,
    ``None`` when the chunk has no live route."""

    def __init__(self, *, chunk_id: str, holder: str | None) -> None:
        super().__init__(
            f"chunk {chunk_id} has no live route" if holder is None else f"chunk {chunk_id} is held by another runner"
        )
        self.chunk_id = chunk_id
        self.holder = holder


def refuse_paused_runner(registration: RunnerRegistration | None, *, runner_id: str) -> RunnerRegistration:
    """Refuse, in order, an unregistered, retired, version-refused, or paused runner; return its registration."""
    if registration is None:
        raise ClaimDeniedUnregistered(runner_id=runner_id)
    match registration.claim_bar():
        case ClaimBar.UNREGISTERED:
            raise ClaimDeniedUnregistered(runner_id=runner_id)
        case ClaimBar.RETIRED:
            registration.refuse_if_retired(action="claim")
        case ClaimBar.VERSION_REFUSED:
            refuse_version_refused(registration)
        case ClaimBar.PAUSED:
            raise ClaimDeniedPaused(runner_id=runner_id)
        case None:
            pass
    return registration


def refuse_version_refused(registration: RunnerRegistration) -> None:
    """Refuse a claim by a runner whose latest registration the hub's window refused."""
    if registration.version_refusal is not None:
        raise ClaimDeniedVersionRefused(
            runner_id=registration.runner_id,
            reason=registration.version_refusal,
            version=registration.reported_version,
        )


def refuse_unserved_project(registration: RunnerRegistration, *, chunk_id: str, project_id: str) -> None:
    """Refuse a claim on chunk ``chunk_id`` of project ``project_id`` by a runner whose served declaration does not
    serve it (:class:`ClaimDeniedIncompatible`, reason ``project``) — an empty declaration serves nothing."""
    if not registration.serves(project_id):
        raise ClaimDeniedIncompatible(
            chunk_id=chunk_id,
            runner_id=registration.runner_id,
            reason=ClaimDenialReason.PROJECT,
            project_id=project_id,
        )


def refuse_unadmitted_binding(
    registration: RunnerRegistration, host: Host | None, *, chunk_id: str, project_id: str, workspace_id: str
) -> None:
    """Refuse a claim through ``workspace_id`` that the runner's declaration and its host's latest report do not admit
    (:class:`ClaimDeniedIncompatible`, reason ``binding``) — what the matched peek would not have offered."""
    if not WorkEligibility(registration, host).admits_claim(project_id, workspace_id):
        raise ClaimDeniedIncompatible(
            chunk_id=chunk_id,
            runner_id=registration.runner_id,
            reason=ClaimDenialReason.BINDING,
            project_id=project_id,
        )


def refuse_rekey(
    route: Route | None, facts: ChunkFacts, *, chunk_id: str, runner_id: str, expected_route_id: str | None = None
) -> None:
    """Refuse rotating ``route``'s token once its chunk has ended (:class:`RekeyDeniedTerminal`):
    a route left on a stopped or done chunk confers no tenure, so no token is minted for it."""
    if (
        route is None
        or route.runner_id != runner_id
        or (expected_route_id is not None and route.route_id != expected_route_id)
    ):
        raise RekeyDeniedNotHolder(chunk_id=chunk_id, holder=None if route is None else route.runner_id)
    status = facts.status()
    if not verb_legal_from(ChunkVerb.REKEY_ROUTE_TOKEN, status):
        raise RekeyDeniedTerminal(chunk_id=route.chunk_id, status=status)


def first_unmet_prerequisite(
    chunk_id: str, edges: Sequence[DependencyEdge], prerequisite_facts: Mapping[str, ChunkFacts]
) -> str | None:
    """The earliest-declared standing edge naming ``chunk_id`` as dependent whose prerequisite does
    not meet it (:meth:`DependencyEdge.met_by`) — ``None`` when every such edge is met. No
    dependent-status filter: claim judges its own chunk whatever it derives."""
    for edge in edges:
        if edge.dependent_chunk_id != chunk_id:
            continue
        facts = prerequisite_facts.get(edge.prerequisite_chunk_id)
        if not edge.met_by(facts.status() if facts is not None else None):
            return edge.prerequisite_chunk_id
    return None


@domain_model
@dataclass(frozen=True)
class ClaimAdmission:
    """Whether a runner may claim a chunk, judged on what the claim lock read. Refusals run in a fixed order,
    each its own error: unregistered (never connected included), retired, refused on version, ended, held route, not
    ``ready``, unmet prerequisite, a project the runner does not serve, a workspace its bindings and host do not
    admit, then incapable runner. The
    runner-paused brake is judged before the lock (:func:`refuse_paused_runner`)."""

    chunk: Chunk
    graph: Graph
    facts: ChunkFacts | None

    def node(
        self,
        *,
        runner_id: str,
        existing_route: Route | None,
        unmet_prerequisite: str | None,
        registration: RunnerRegistration | None,
        host: Host | None,
        workspace_id: str,
        environment_ids: Sequence[str] | None = None,
        shell_checks: bool = False,
    ) -> Node:
        """The node the claim lands the chunk at, or the refusal. Its envelope is built from it."""
        if registration is None or registration.never_connected():
            raise ClaimDeniedUnregistered(runner_id=runner_id)
        registration.refuse_if_retired(action="claim")
        refuse_version_refused(registration)
        chunk_id = self.chunk.chunk_id
        facts = ChunkFacts.or_default(self.facts)
        status = facts.status() if self.facts is not None else ChunkStatus.NOT_READY
        if not holds_claim(status):
            raise ClaimDeniedTerminal(chunk_id=chunk_id, status=status)
        if existing_route is not None:
            raise ClaimConflict(held_by_runner_id=existing_route.runner_id)
        if not verb_legal_from(ChunkVerb.CLAIM, status):
            raise ClaimDeniedNotReady(chunk_id=chunk_id, status=status)
        if unmet_prerequisite is not None:
            raise ClaimDeniedDependency(chunk_id=chunk_id, prerequisite_chunk_id=unmet_prerequisite)
        project_id = self.chunk.require_project()
        refuse_unserved_project(registration, chunk_id=chunk_id, project_id=project_id)
        refuse_unadmitted_binding(
            registration, host, chunk_id=chunk_id, project_id=project_id, workspace_id=workspace_id
        )
        if environment_ids is not None and (
            not WorkEligibility(registration, host).admits_demand(
                project_id, self.chunk.environments_wanted, workspace_id
            )
            or len(environment_ids) != self.chunk.environments_wanted
            or any(not environment_id for environment_id in environment_ids)
            or len(set(environment_ids)) != len(environment_ids)
        ):
            raise ClaimDeniedIncompatible(chunk_id=chunk_id, runner_id=runner_id, reason=ClaimDenialReason.ENVIRONMENT)
        node = facts.current_node(self.graph)
        if node is None:  # pragma: no cover - a pinned graph always resolves its own node
            raise ClaimConflict(held_by_runner_id=runner_id)
        if not EligibilityCheck(
            self.chunk, self.graph, node, registration.capabilities, shell_checks and registration.shell_checks
        ).eligible:
            raise ClaimDeniedIncompatible(chunk_id=chunk_id, runner_id=runner_id)
        return node


@domain_model
@dataclass(frozen=True)
class ClaimResult:
    """A won claim — the route fact, its first node envelope, and the route's plaintext
    capability token. ``route_token`` is returned exactly once, here; only
    its sha256 hash is persisted. ``route_id`` is the freshly-minted route
    id, which :class:`~winter_fleet.hub.domain.runners.route.Route` itself does not carry."""

    route: Route
    envelope: Envelope
    route_token: str
    route_id: str


class ClaimService:
    """Claim a chunk for a runner, exactly-one-wins, and paused-runners-need-not-apply."""

    def __init__(
        self,
        *,
        route: IWriteChunkRouteRepository,
        artifacts: IReadChunkArtifactsRepository,
        graphs: IReadGraphRepository,
        registry: IReadRunnerRegistry,
        hosts: IReadHostRegistry,
        retired: RetiredRunnerGuard,
        transactions: IHubTransactions,
        records: IReadChunkRecordRepository,
        facts: IReadChunkFactsRepository,
        dependencies: IReadChunkDependenciesRepository,
        targets: ChunkTargetCapture,
        clock: IClock,
        label: WorkRefLabel,
    ) -> None:
        self._route = route
        self._artifacts = artifacts
        # Re-resolves the chunk's graph fresh under the lock — see `_claim`.
        self._graphs = graphs
        # The pre-lock paused-runner peek only — every guard read inside the CAS itself
        # is a repository read in the locked transaction instead (`_claim`'s own re-fetch).
        self._registry = registry
        # The host report the claim re-judges its binding against, read on the locked unit.
        self._hosts = hosts
        # The one write entry: each decision opens a unit, locks the chunk, and re-reads in it.
        self._transactions = transactions
        self._records = records
        self._facts = facts
        self._dependencies = dependencies
        # The rekey's refusal; the claim refuses through the registration it already reads.
        self._retired = retired
        # Captures the chunk's repository targets in the route's own locked unit.
        self._targets = targets
        self._clock = clock
        self._label = label

    @property
    def registry(self) -> IReadRunnerRegistry:
        return self._registry

    # runner_id resolves a paused-runner guard, a domain rule (bzh:domain-takes-objects).
    # ast-grep-ignore: bzh:domain-takes-objects
    def claim(
        self,
        chunk: Chunk,
        graph: Graph,
        *,
        runner_id: str,
        workspace_id: str,
        environment_ids: list[str],
        repository_targets: Mapping[str, str | tuple[str, str]] | None = None,
        shell_checks: bool = False,
    ) -> ClaimResult:
        """``repository_targets`` are the branches, by repository id, the runner prepared its environments at;
        ``None`` from a runner that names none."""
        # Checked before the lock: a paused runner is refused regardless of whether it
        # would have won the race, so there is nothing here for the CAS to serialize.
        refuse_paused_runner(self._registry.get_runner(runner_id), runner_id=runner_id)
        with self._transactions.begin() as unit:
            return self._claim(
                unit.lock_chunks([chunk.chunk_id]),
                chunk,
                graph,
                runner_id=runner_id,
                workspace_id=workspace_id,
                environment_ids=environment_ids,
                repository_targets=repository_targets,
                shell_checks=shell_checks,
            )

    def _claim(
        self,
        transaction: LockedTransaction,
        chunk: Chunk,
        graph: Graph,
        *,
        runner_id: str,
        workspace_id: str,
        environment_ids: list[str],
        repository_targets: Mapping[str, str | tuple[str, str]] | None,
        shell_checks: bool,
    ) -> ClaimResult:
        # Re-read the chunk under the lock: an edit that landed first may have
        # moved `graph_id`/`model` since the edge resolved the handed-in objects.
        current = self._records.get(chunk.chunk_id, transaction=transaction)
        if current is None:  # pragma: no cover - the chunk cannot vanish mid-claim
            raise ClaimConflict(held_by_runner_id=runner_id)
        if current.graph_id != chunk.graph_id:
            fresh_graph = self._graphs.get(current.graph_id)
            if fresh_graph is None:  # pragma: no cover - a pinned graph always resolves
                raise ClaimConflict(held_by_runner_id=runner_id)
            graph = fresh_graph
        chunk = current

        facts = self._facts.load_facts(chunk.chunk_id, transaction=transaction)
        # Every guard input is re-read under the lock — a stop, an edge, a completion, or a
        # capability change can land after the pre-lock peek.
        edges = self._dependencies.standing_edges_for(chunk.chunk_id, transaction=transaction)
        prerequisites = [e.prerequisite_chunk_id for e in edges if e.dependent_chunk_id == chunk.chunk_id]
        registration = self._registry.get_runner(runner_id, transaction=transaction)
        host = (
            self._hosts.get_host(registration.host_id, transaction=transaction)
            if registration is not None and registration.host_id is not None
            else None
        )
        ClaimAdmission(chunk, graph, facts).node(
            runner_id=runner_id,
            existing_route=self._route.route_of(chunk.chunk_id, transaction=transaction),
            unmet_prerequisite=first_unmet_prerequisite(
                chunk.chunk_id, edges, self._facts.load_facts_for(prerequisites, transaction=transaction)
            ),
            registration=registration,
            host=host,
            workspace_id=workspace_id,
            environment_ids=environment_ids,
            shell_checks=shell_checks,
        )
        now = self._clock.now()
        # The runner prepared before it claimed: its environments must stand at the targets this claim fixes for every
        # later lease.
        captured = self._targets.capture_prepared(
            TargetChunk(chunk.chunk_id, chunk.project_id), repository_targets, at=now, transaction=transaction
        )
        if captured is None:
            raise ClaimDeniedIncompatible(
                chunk_id=chunk.chunk_id, runner_id=runner_id, reason=ClaimDenialReason.TARGETS
            )

        route = Route(
            chunk_id=chunk.chunk_id,
            runner_id=runner_id,
            workspace_id=workspace_id,
            environment_ids=list(environment_ids),
            shell_checks=shell_checks,
            created_at=now,
        )
        # Minted fresh per acquisition: the plaintext is returned once and
        # never stored — only its sha256 hash lands, in the same write as record_route.
        route_token = secrets.token_urlsafe(_ROUTE_TOKEN_BYTES)
        route_id = self._route.record_route(
            route,
            token_hash=TokenHash(route_token).hex,
            at=now,
            transaction=transaction,
            step_node_id=_worker_step(graph, ChunkFacts.or_default(facts).current_node_id() or graph.entry_node_id),
        )
        _CP_CLAIM_AFTER_PERSIST_BEFORE_RESPONSE.reached()

        # Envelope assembly stays outside the locked transaction's read set — the
        # artifact load is no part of the exactly-one-wins decision itself.
        envelope = Envelope.current(
            chunk,
            graph,
            ChunkFacts.or_default(facts),
            self._artifacts.load_artifacts(chunk.chunk_id),
            label=self._label,
        )
        return ClaimResult(route=route, envelope=envelope, route_token=route_token, route_id=route_id)

    def require_compatible_holder(self, envelope: Envelope, *, runner_id: str) -> None:
        """Never send executable work from a shell graph to a downgraded holder."""
        if requires_shell(envelope.graph):
            chunk_id = envelope.chunk.chunk_id
            self._require_shell_route(self._route.route_of(chunk_id), chunk_id=chunk_id, runner_id=runner_id)

    def _require_shell_route(
        self, route: Route | None, *, chunk_id: str, runner_id: str, transaction: LockedTransaction | None = None
    ) -> None:
        registration = self._registry.get_runner(runner_id, transaction=transaction)
        if not compatible_shell_holder(route, registration, runner_id):
            raise ClaimDeniedIncompatible(chunk_id=chunk_id, runner_id=runner_id)

    def rekey(self, route: Route, *, runner_id: str, expected_route_id: str | None = None) -> str:
        """Rotate a live route's capability token — the lost-plaintext recovery: a claim whose route-token
        response was never read back has no other way to learn it. Appends a new ``route_token_minted`` fact
        (``bzh:facts-not-status``), newest-fact-wins, re-run idempotent. The holder and the ended-chunk guards
        are re-read under the chunk-row lock (``bzh:store-exclusive-write``): :class:`RekeyDeniedNotHolder` when
        the current route is not held by the caller, :func:`refuse_rekey` for an ended chunk."""
        self._retired.refuse_if_retired(runner_id, action="route-token rekey")
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([route.chunk_id])
            current = self._route.route_of(route.chunk_id, transaction=transaction)
            refuse_rekey(
                current,
                ChunkFacts.or_default(self._facts.load_facts(route.chunk_id, transaction=transaction)),
                chunk_id=route.chunk_id,
                runner_id=runner_id,
                expected_route_id=expected_route_id,
            )
            chunk = self._records.get(route.chunk_id, transaction=transaction)
            graph = (
                self._graphs.get_many([chunk.graph_id], transaction=transaction).get(chunk.graph_id)
                if chunk is not None
                else None
            )
            if graph is None:
                raise ClaimDeniedIncompatible(chunk_id=route.chunk_id, runner_id=runner_id)
            if requires_shell(graph):
                self._require_shell_route(
                    current, chunk_id=route.chunk_id, runner_id=runner_id, transaction=transaction
                )
            route_token = secrets.token_urlsafe(_ROUTE_TOKEN_BYTES)
            self._route.record_route_token(
                route.chunk_id, token_hash=TokenHash(route_token).hex, at=self._clock.now(), transaction=transaction
            )
        return route_token


def _worker_step(graph: Graph, node_id: str) -> str | None:
    """``node_id`` when a claim there starts a runner's step; ``None`` at a gate or a hub step, which a claim
    starts no visit at — a gate is judged by a person, and a hub step starts at its first turn."""
    return node_id if NextStep.of(graph, node_id).kind is NextStepKind.ADVANCE else None
