"""Chunk dependency edges — declare and release.

A chunk names the chunks it depends on; :func:`decide_declare` owns declaration rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import PRE_CLAIM_STATUSES, Chunk, ChunkFacts, ChunkVerb, DependencyEdge
from winter_fleet.hub.domain.chunk.ports.dependencies import (
    DEPENDENCIES_LOCK,
    FoldMint,
    IReadChunkDependenciesRepository,
    IWriteChunkDependenciesRepository,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.lifecycle import IReadChunkLifecycleRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, ReadTransaction


class DependentNotEditable(Exception):
    """The dependent chunk is outside :data:`PRE_CLAIM_STATUSES` — mirrors
    :class:`~winter_fleet.hub.domain.operations.edit.ChunkNotEditable`'s shape for the one status window
    this service consults."""

    def __init__(self, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(f"chunk {chunk_id} is {status.value}, dependencies are not declarable at this status")
        self.chunk_id = chunk_id
        self.status = status


class DependencyWouldCloseCycle(Exception):
    """Declaring this edge would close a cycle in the standing dependency graph. A
    self-edge (``dependent_chunk_id == prerequisite_chunk_id``) is the trivial cycle and
    raises this too — there is no separate exception for it."""

    def __init__(self, dependent_chunk_id: str, prerequisite_chunk_id: str) -> None:
        super().__init__(
            f"chunk {dependent_chunk_id} depending on {prerequisite_chunk_id} would close a cycle "
            "in the standing dependency graph"
        )
        self.dependent_chunk_id = dependent_chunk_id
        self.prerequisite_chunk_id = prerequisite_chunk_id


class NoStandingDependencyToRelease(Exception):
    """A release named an ordered pair with no standing edge."""

    def __init__(self, dependent_chunk_id: str, prerequisite_chunk_id: str) -> None:
        super().__init__(f"no standing dependency of {dependent_chunk_id} on {prerequisite_chunk_id}")
        self.dependent_chunk_id = dependent_chunk_id
        self.prerequisite_chunk_id = prerequisite_chunk_id


class PrerequisiteIsEphemeral(Exception):
    """A **declaration** named an ephemeral (grouped-away or deleted) prerequisite, as read
    under the row lock. Release never raises it."""

    def __init__(self, chunk_id: str) -> None:
        super().__init__(f"chunk {chunk_id} is ephemeral and cannot be named as a prerequisite")
        self.chunk_id = chunk_id


@domain_model
@dataclass(frozen=True)
class PrerequisiteScope:
    """The prerequisite fact :meth:`DependencyService.declare` reads, resolved at the edge
    (``bzh:domain-takes-objects``): only its ``chunk_id``. A prerequisite minted but since gone
    ephemeral (grouped-away or deleted) has no chunk to load, so a loaded chunk and such an id
    both reach the rule as this scope; whether it is ephemeral stays the rule's to decide, under the lock."""

    chunk_id: str


@domain_model
@dataclass(frozen=True)
class EdgeToDeclare:
    """:func:`decide_declare`'s admission: the ordered pair to mint a fresh standing edge for."""

    dependent_chunk_id: str
    prerequisite_chunk_id: str


def decide_declare(
    standing: Sequence[DependencyEdge],
    *,
    dependent: Chunk,
    dependent_facts: ChunkFacts | None,
    prerequisite_chunk_id: str,
    prerequisite_ephemeral: bool,
) -> DependencyEdge | EdgeToDeclare:
    """Decide a declaration of ``dependent`` on ``prerequisite_chunk_id`` over the loaded standing edges,
    the first rule that fires deciding: an already-standing pair replays as that edge; a dependent with no
    facts is :class:`ChunkNotFound`; then :class:`DependentNotEditable`, :class:`PrerequisiteIsEphemeral`
    (a minted prerequisite is admitted at any status), and :class:`DependencyWouldCloseCycle`.
    Otherwise the pair to mint."""
    existing = next(
        (
            edge
            for edge in standing
            if edge.dependent_chunk_id == dependent.chunk_id and edge.prerequisite_chunk_id == prerequisite_chunk_id
        ),
        None,
    )
    if existing is not None:
        return existing
    if dependent_facts is None:
        raise ChunkNotFound(dependent.chunk_id)
    if not dependent_facts.admits(ChunkVerb.DECLARE_DEPENDENCY):
        raise DependentNotEditable(dependent.chunk_id, dependent_facts.status())
    if prerequisite_ephemeral:
        raise PrerequisiteIsEphemeral(prerequisite_chunk_id)
    if would_close_a_cycle(standing, [(dependent.chunk_id, prerequisite_chunk_id)]):
        raise DependencyWouldCloseCycle(dependent.chunk_id, prerequisite_chunk_id)
    return EdgeToDeclare(dependent_chunk_id=dependent.chunk_id, prerequisite_chunk_id=prerequisite_chunk_id)


class DependencyService:
    """Declare and release a dependency edge between two chunks — the operator's ``a
    depends on b`` and its release."""

    def __init__(
        self,
        *,
        dependencies: IWriteChunkDependenciesRepository,
        facts: IReadChunkFactsRepository,
        lifecycle: IReadChunkLifecycleRepository,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._dependencies = dependencies
        self._facts = facts
        self._lifecycle = lifecycle
        # ``bzh:store-exclusive-write`` — the unit that row-locks the two named chunks.
        self._transactions = transactions
        self._clock = clock

    @property
    def dependencies(self) -> IWriteChunkDependenciesRepository:
        return self._dependencies

    def declare(self, dependent: Chunk, prerequisite: PrerequisiteScope, *, by: str) -> DependencyEdge:
        """Declare that ``dependent`` depends on ``prerequisite``.

        Reads the standing edges, the dependent's facts, and the prerequisite's ephemerality under
        the lock, and writes whatever :func:`decide_declare` decides."""
        prerequisite_id = prerequisite.chunk_id
        with self._transactions.begin() as unit:
            transaction = unit.lock_set(chunks=[dependent.chunk_id, prerequisite_id], keys=[DEPENDENCIES_LOCK])
            decision = decide_declare(
                self._dependencies.list_standing_edges(transaction=transaction),
                dependent=dependent,
                dependent_facts=self._facts.load_facts(dependent.chunk_id, transaction=transaction),
                prerequisite_chunk_id=prerequisite_id,
                prerequisite_ephemeral=self._lifecycle.is_ephemeral(prerequisite_id, transaction=transaction),
            )
            if isinstance(decision, DependencyEdge):
                return decision
            return self._dependencies.declare(
                decision.dependent_chunk_id,
                decision.prerequisite_chunk_id,
                by=by,
                at=self._clock.now(),
                transaction=transaction,
            )

    def release(self, edge: DependencyEdge, *, by: str) -> DependencyEdge:
        """Release ``edge``'s ``(dependent_chunk_id, prerequisite_chunk_id)`` pair — the
        store resolves whichever edge currently stands for it, not necessarily ``edge``
        itself, so a pair released then freshly re-declared releases the new edge,
        silently, in ``edge``'s place. Admitted whenever some edge stands for the pair
        (no status window); refuses, writing nothing, when none does."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_set(keys=[DEPENDENCIES_LOCK])
            released = self._dependencies.release(
                edge.dependent_chunk_id,
                edge.prerequisite_chunk_id,
                by=by,
                at=self._clock.now(),
                transaction=transaction,
            )
            if released is None:
                raise NoStandingDependencyToRelease(edge.dependent_chunk_id, edge.prerequisite_chunk_id)
            return released


def derive_blocked_prerequisites(
    standing_edges: Iterable[DependencyEdge], statuses: Mapping[str, ChunkStatus]
) -> dict[str, list[str]]:
    """Every unmet prerequisite per dependent chunk id, in declared order — never folded into
    :class:`ChunkFacts` (``bzh:facts-not-status``). Only a dependent read at :data:`PRE_CLAIM_STATUSES` derives
    any; a dependent absent from ``statuses`` reads as its default ``not_ready``. ``standing_edges`` must already
    carry the order of
    :meth:`~winter_fleet.hub.domain.chunk.ports.dependencies.IReadChunkDependenciesRepository.list_standing_edges`.
    A dependent with none is absent from the result rather than carrying an empty list.
    Full rule: `blizzard-context:/domain/work/statuses.md` §The blocked marking."""
    unmet: dict[str, list[str]] = {}
    for edge in standing_edges:
        dependent_status = statuses.get(edge.dependent_chunk_id)
        if dependent_status is not None and dependent_status not in PRE_CLAIM_STATUSES:
            continue
        if edge.met_by(statuses.get(edge.prerequisite_chunk_id)):
            continue
        unmet.setdefault(edge.dependent_chunk_id, []).append(edge.prerequisite_chunk_id)
    return unmet


def derive_blocked_markings(
    standing_edges: Iterable[DependencyEdge], statuses: Mapping[str, ChunkStatus]
) -> dict[str, str]:
    """The blocked marking per dependent chunk id — :func:`derive_blocked_prerequisites` narrowed to the one
    prerequisite the marking names, the earliest-declared of the unmet set."""
    return {
        dependent: prerequisites[0]
        for dependent, prerequisites in derive_blocked_prerequisites(standing_edges, statuses).items()
    }


@domain_model
@dataclass(frozen=True)
class HiddenNeighbors:
    """Whether a chunk waits on an unmet prerequisite its reader cannot see, and whether one they cannot see depends on
    it."""

    waits: bool = False
    depended_on: bool = False


class HiddenDependencies:
    """What a reader kept to some projects is told of the standing edges they cannot see: only that there is one. Its
    ports read the whole tenant."""

    def __init__(self, *, dependencies: IReadChunkDependenciesRepository, facts: IReadChunkFactsRepository) -> None:
        self._dependencies = dependencies
        self._facts = facts

    def waiting(self, dependents: Mapping[str, ChunkStatus], shown: Iterable[DependencyEdge]) -> frozenset[str]:
        """The ``dependents``, by id at their statuses, that wait on an unmet prerequisite through an edge not among
        ``shown``, the edges the reader sees."""
        pre_claim = [chunk_id for chunk_id, status in dependents.items() if status in PRE_CLAIM_STATUSES]
        if not pre_claim:
            return frozenset()
        hidden = _less(self._dependencies.standing_edges_for_dependents(pre_claim), shown)
        return self._unmet(hidden, dependents, transaction=None)

    def around(
        self,
        chunk_id: str,
        status: ChunkStatus,
        shown: Iterable[DependencyEdge],
        *,
        transaction: ReadTransaction | None = None,
    ) -> HiddenNeighbors:
        """What stands around the chunk at ``status`` through the edges not among ``shown``."""
        hidden = _less(self._dependencies.standing_edges_for(chunk_id, transaction=transaction), shown)
        ahead = [edge for edge in hidden if edge.dependent_chunk_id == chunk_id]
        return HiddenNeighbors(
            waits=bool(self._unmet(ahead, {chunk_id: status}, transaction=transaction)),
            depended_on=any(edge.prerequisite_chunk_id == chunk_id for edge in hidden),
        )

    def _unmet(
        self,
        edges: Sequence[DependencyEdge],
        dependents: Mapping[str, ChunkStatus],
        *,
        transaction: ReadTransaction | None,
    ) -> frozenset[str]:
        prerequisites = sorted({edge.prerequisite_chunk_id for edge in edges})
        if not prerequisites:
            return frozenset()
        facts = self._facts.status_facts_for(prerequisites, transaction=transaction)
        statuses = {**dependents, **{chunk_id: each.status() for chunk_id, each in facts.items()}}
        return frozenset(derive_blocked_prerequisites(edges, statuses))


def _less(standing: Iterable[DependencyEdge], shown: Iterable[DependencyEdge]) -> list[DependencyEdge]:
    seen = {edge.dependency_id for edge in shown}
    return [edge for edge in standing if edge.dependency_id not in seen]


@domain_model
@dataclass(frozen=True)
class BlockedMarking:
    """A dependent's blocked marking: the earliest-declared unmet prerequisite it names, and how many
    prerequisites are unmet in all. Full rule: `blizzard-context:/domain/work/statuses.md` §The blocked
    marking."""

    prerequisite_chunk_id: str
    unmet_count: int

    @classmethod
    def of(cls, unmet_prerequisite_chunk_ids: Sequence[str] | None) -> BlockedMarking | None:
        """The marking over one dependent's whole unmet set, in declared order — one entry of
        :func:`derive_blocked_prerequisites`. An absent or empty set is no marking."""
        if not unmet_prerequisite_chunk_ids:
            return None
        return cls(prerequisite_chunk_id=unmet_prerequisite_chunk_ids[0], unmet_count=len(unmet_prerequisite_chunk_ids))


@domain_model
@dataclass(frozen=True)
class ChunkNeighbor:
    """One neighbor at one hop of :func:`derive_chunk_neighborhood`. ``status`` is ``None`` only
    when the neighbor's facts fail to resolve, and the edge is still drawn; ``satisfied`` per
    `blizzard-context:/domain/work/statuses.md` §The neighborhood."""

    chunk_id: str
    status: ChunkStatus | None
    satisfied: bool


@domain_model
@dataclass(frozen=True)
class ChunkNeighborhood:
    """A chunk's standing edges one hop each way."""

    prerequisites: list[ChunkNeighbor]
    dependents: list[ChunkNeighbor]


def derive_chunk_neighborhood(
    chunk_id: str, edges: Iterable[DependencyEdge], statuses: Mapping[str, ChunkStatus]
) -> ChunkNeighborhood:
    """A sibling of :func:`derive_blocked_markings`, answering a different question: every edge naming
    ``chunk_id``, for a chunk at any status. ``edges`` must already be in the order of
    :meth:`~winter_fleet.hub.domain.chunk.ports.dependencies.IReadChunkDependenciesRepository.standing_edges_for`,
    and ``statuses`` must carry ``chunk_id``'s own status. Full rule: `blizzard-context:/domain/work/statuses.md` §The
    neighborhood."""
    prerequisites: list[ChunkNeighbor] = []
    dependents: list[ChunkNeighbor] = []
    subject_done = DependencyEdge.met_by(statuses.get(chunk_id))
    for edge in edges:
        if edge.dependent_chunk_id == chunk_id:
            neighbor_status = statuses.get(edge.prerequisite_chunk_id)
            prerequisites.append(
                ChunkNeighbor(
                    chunk_id=edge.prerequisite_chunk_id,
                    status=neighbor_status,
                    satisfied=DependencyEdge.met_by(neighbor_status),
                )
            )
        if edge.prerequisite_chunk_id == chunk_id:
            dependents.append(
                ChunkNeighbor(
                    chunk_id=edge.dependent_chunk_id,
                    status=statuses.get(edge.dependent_chunk_id),
                    satisfied=subject_done,
                )
            )
    return ChunkNeighborhood(prerequisites=prerequisites, dependents=dependents)


def would_close_a_cycle(standing: Iterable[DependencyEdge], added: list[tuple[str, str]]) -> bool:
    """Would folding ``added``'s ordered ``(dependent, prerequisite)`` pairs into ``standing``'s edges close a cycle
    in the resulting graph? ``standing`` is assumed acyclic already, so a cycle can only pass through one of
    ``added`` — one pair or a whole fold's edge set alike."""
    graph: dict[str, list[str]] = {}
    for edge in standing:
        graph.setdefault(edge.dependent_chunk_id, []).append(edge.prerequisite_chunk_id)
    for dependent, prerequisite in added:
        graph.setdefault(dependent, []).append(prerequisite)

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {}

    def visit(node: str) -> bool:
        color[node] = GRAY
        for neighbor in graph.get(node, []):
            state = color.get(neighbor, WHITE)
            if state == GRAY:
                return True
            if state == WHITE and visit(neighbor):
                return True
        color[node] = BLACK
        return False

    return any(visit(node) for node in list(graph) if color.get(node, WHITE) == WHITE)


@domain_model
@dataclass(frozen=True)
class FoldEdgePlan:
    """Per-target dependency-edge rewrite instructions for one fold: the release/mint
    pairing to apply inside each target's own atomic write,
    plus the untouched remainder of ``standing`` the cycle check runs against."""

    release_by_target: dict[str, list[str]]
    mint_by_target: dict[str, list[FoldMint]]
    remaining: list[DependencyEdge]


def plan_fold(standing: list[DependencyEdge], survivor_id: str, folded_ids: list[str]) -> FoldEdgePlan:
    """The dependency-edge side of folding ``folded_ids`` into ``survivor_id``: every standing edge naming a
    folded chunk in either role is released, and its remapped pair is minted — at the instant the edge was first
    declared — unless it collapses to a self-edge or duplicates a pair already resulting. Where pairs collapse the
    earliest ``declared_at`` wins: a later-declared unfolded standing edge on the same pair is released too and the
    pair re-minted at the earlier instant. ``standing`` is in declared order. Raises nothing — the caller checks
    :func:`would_close_a_cycle` first. Why the instant carries:
    `blizzard-context:/domain/work/statuses.md` §The blocked marking."""
    folded = set(folded_ids)

    def remap(chunk_id: str) -> str:
        return survivor_id if chunk_id in folded else chunk_id

    release_by_target: dict[str, list[str]] = {cid: [] for cid in folded_ids}
    mint_by_target: dict[str, list[FoldMint]] = {cid: [] for cid in folded_ids}
    remaining = [e for e in standing if e.dependent_chunk_id not in folded and e.prerequisite_chunk_id not in folded]
    unfolded_by_pair = {(e.dependent_chunk_id, e.prerequisite_chunk_id): e for e in remaining}
    minted_pairs: set[tuple[str, str]] = set()
    superseded: set[str] = set()

    for edge in standing:
        dep_folded = edge.dependent_chunk_id in folded
        prereq_folded = edge.prerequisite_chunk_id in folded
        if not dep_folded and not prereq_folded:
            continue
        owner = edge.dependent_chunk_id if dep_folded else edge.prerequisite_chunk_id
        release_by_target[owner].append(edge.dependency_id)
        pair = (remap(edge.dependent_chunk_id), remap(edge.prerequisite_chunk_id))
        if pair[0] == pair[1] or pair in minted_pairs:
            continue
        existing = unfolded_by_pair.get(pair)
        if existing is not None:
            if existing.declared_at <= edge.declared_at:
                continue
            release_by_target[owner].append(existing.dependency_id)
            superseded.add(existing.dependency_id)
            del unfolded_by_pair[pair]
        minted_pairs.add(pair)
        mint_by_target[owner].append(FoldMint(pair[0], pair[1], edge.declared_at))

    remaining = [e for e in remaining if e.dependency_id not in superseded]
    return FoldEdgePlan(release_by_target=release_by_target, mint_by_target=mint_by_target, remaining=remaining)
