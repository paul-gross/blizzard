"""Queue-shaping domain — ``ready``/``not_ready`` reordering and grouping.

Order derives from appended position facts; grouping folds work refs into the survivor
and discards the rest as ephemeral. Neither touches an acquired chunk, but their scopes
differ: grouping needs only an unheld chunk, while reordering ranks the
``ready`` queue and ``not_ready`` list independently (``bzh:ranking-is-per-list``)."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Protocol

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.hub.domain.chunk.dependencies import FoldEdgePlan, plan_fold, would_close_a_cycle
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import (
    PRE_CLAIM_STATUSES,
    Chunk,
    ChunkFacts,
    ChunkVerb,
    DependencyEdge,
    verb_legal_from,
)
from winter_fleet.hub.domain.chunk.ports.dependencies import (
    DEPENDENCIES_LOCK,
    FoldTarget,
    IWriteChunkDependenciesRepository,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.queue import (
    BACKLOG_RANKING_LOCK,
    READY_RANKING_LOCK,
    IReadChunkQueueRepository,
    IWriteChunkQueueRepository,
    QueueList,
)
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository, QueueKey
from winter_fleet.hub.domain.chunk.ports.work_refs import IWriteChunkWorkRefsRepository
from winter_fleet.hub.domain.execution.eligibility import EligibilityCheck
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.kernel import float_slots
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.pagination import MalformedCursor, decode_cursor, encode_cursor
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.runners.registration import RunnerCapability
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.domain.urgency.order import OrderMove, UrgencyOrder
from winter_fleet.hub.domain.urgency.ports import IReadUrgencyOrder

_log = get_logger("winter_fleet.hub.queue")

# Grouping stays actor-less on the wire; every fold edge is stamped with this fixed actor.
FOLD_ACTOR = "fold"


def queue_match_policy(value: QueueMatchPolicy | Unrecognized) -> QueueMatchPolicy:
    """The policy a peek is read under. A value this build does not know reads as :attr:`QueueMatchPolicy.PASS_OVER`
    (``docs/versioning.md``'s round-trip-the-unrecognized rule)."""
    return value if isinstance(value, QueueMatchPolicy) else QueueMatchPolicy.PASS_OVER


@domain_model
@dataclass(frozen=True)
class MatchedEntry:
    """The one ready chunk :func:`select_matched_entry` returns, at its own position in
    the unmutated ready order — the order itself is never reshaped, only scanned
    past."""

    chunk: Chunk
    position: int
    shell_node: bool = False


def claim_order(ranked: Sequence[Chunk], order: UrgencyOrder) -> list[Chunk]:
    """``ranked`` — the ready chunks in rank order — in claim order: grouped by each chunk's urgency's place in
    ``order.live()``, rank order kept within a group. A chunk whose urgency is absent or not live sorts after every live
    group rather than being dropped. Derived on every read, never stored."""
    place = {p.urgency_id: index for index, p in enumerate(order.live())}
    last = len(place)
    return sorted(ranked, key=lambda chunk: place.get(chunk.urgency_id, last) if chunk.urgency_id is not None else last)


class PassedReason(Enum):
    """Why the walk judged a chunk unusable before its choice."""

    BLOCKED = "blocked"
    INELIGIBLE = "ineligible"


@domain_model
@dataclass(frozen=True)
class PassedEntry:
    """One chunk the walk judged unusable. A blocked entry also names the first prerequisite of its marking and the
    marking's count."""

    chunk: Chunk
    position: int
    reason: PassedReason
    prerequisite: str | None = None
    prerequisite_count: int = 0


@domain_model
@dataclass(frozen=True)
class MatchedWalk:
    """What the matched walk did: its ``choice``, the chunks it ``passed`` (judged unusable, in claim order), and how
    many chunks it never looked at because their project is outside ``served`` (``unserved``) or the caller is never
    offered them (``excluded``)."""

    choice: MatchedEntry | None
    passed: tuple[PassedEntry, ...]
    unserved: int
    excluded: int


def walk_matched_entries(
    chunks: Sequence[Chunk],
    *,
    served: Collection[str],
    graphs: Mapping[str, Graph],
    facts: Mapping[str, ChunkFacts],
    capabilities: Sequence[RunnerCapability],
    blocked: Mapping[str, list[str]],
    policy: QueueMatchPolicy,
    shell_checks: bool = False,
    shell_only: bool = False,
    hold_per_project: bool = False,
    excluded: Collection[str] = frozenset(),
) -> MatchedWalk:
    """The matched peek's own walk over ``chunks`` in claim order (:func:`claim_order`): the first chunk of a project in
    ``served`` the caller can both work (capability-eligible) and claim (not dependency-blocked) is the choice. A chunk
    of a project outside ``served`` is never examined, so it is never the head :attr:`QueueMatchPolicy.HOLD` stops at;
    an empty ``served`` chooses nothing. Under :attr:`QueueMatchPolicy.HOLD` only the served head is examined;
    :attr:`PASS_OVER` walks the whole order. With ``hold_per_project`` the hold is scoped to a project: an unusable
    chunk stops only its own project, whose later chunks are skipped, neither judged nor traced, while the walk goes
    on to the others. A served chunk whose id is in ``excluded`` is skipped as an unserved one is — never examined,
    traced, or a hold's stop — and counted apart. Every position is the chunk's index in ``chunks``. Nothing here reads
    a rank or raises a prerequisite."""
    stopped: set[str | None] = set()
    passed: list[PassedEntry] = []
    unserved = 0
    skipped = 0
    for position, chunk in enumerate(chunks):
        if chunk.project_id not in served:
            unserved += 1
            continue
        if chunk.chunk_id in excluded:
            skipped += 1
            continue
        if chunk.project_id in stopped:
            continue
        graph = graphs.get(chunk.graph_id)
        node = ChunkFacts.or_default(facts.get(chunk.chunk_id)).current_node(graph) if graph else None
        marking = blocked.get(chunk.chunk_id)
        if marking is not None:
            reason = PassedReason.BLOCKED
        elif (
            graph is None
            or node is None
            or (shell_only and node.mode != "shell")
            or not EligibilityCheck(chunk, graph, node, capabilities, shell_checks).eligible
        ):
            reason = PassedReason.INELIGIBLE
        else:
            choice = MatchedEntry(chunk=chunk, position=position, shell_node=node.mode == "shell")
            return MatchedWalk(choice, tuple(passed), unserved, skipped)
        passed.append(
            PassedEntry(
                chunk=chunk,
                position=position,
                reason=reason,
                prerequisite=marking[0] if marking else None,
                prerequisite_count=len(marking) if marking else 0,
            )
        )
        if policy is QueueMatchPolicy.HOLD:
            if not hold_per_project:
                break
            stopped.add(chunk.project_id)
    return MatchedWalk(None, tuple(passed), unserved, skipped)


def select_matched_entry(
    chunks: Sequence[Chunk],
    *,
    served: Collection[str],
    graphs: Mapping[str, Graph],
    facts: Mapping[str, ChunkFacts],
    capabilities: Sequence[RunnerCapability],
    blocked: Mapping[str, list[str]],
    policy: QueueMatchPolicy,
    shell_checks: bool = False,
    shell_only: bool = False,
    hold_per_project: bool = False,
    excluded: Collection[str] = frozenset(),
) -> MatchedEntry | None:
    """The choice of :func:`walk_matched_entries` — the one walk, without its trace."""
    return walk_matched_entries(
        chunks,
        served=served,
        graphs=graphs,
        facts=facts,
        capabilities=capabilities,
        shell_checks=shell_checks,
        shell_only=shell_only,
        blocked=blocked,
        policy=policy,
        hold_per_project=hold_per_project,
        excluded=excluded,
    ).choice


def matched_candidates(
    chunks: Sequence[Chunk],
    *,
    served: Collection[str],
    excluded: Collection[str],
    policy: QueueMatchPolicy,
    hold_per_project: bool,
) -> list[Chunk]:
    """The chunks of ``chunks`` :func:`walk_matched_entries` can examine under the same inputs — the ones whose facts a
    walk needs read. Every served chunk not ``excluded`` under :attr:`QueueMatchPolicy.PASS_OVER`; under a hold only the
    first of those, or the first per project with ``hold_per_project``, since a hold examines nothing past its head."""
    reachable = [chunk for chunk in chunks if chunk.project_id in served and chunk.chunk_id not in excluded]
    if policy is not QueueMatchPolicy.HOLD:
        return reachable
    if not hold_per_project:
        return reachable[:1]
    heads: dict[str | None, Chunk] = {}
    for chunk in reachable:
        heads.setdefault(chunk.project_id, chunk)
    return list(heads.values())


class ChunkNotGroupable(ValueError):
    """A group op named a chunk that is not free to be folded away — outside
    :data:`~winter_fleet.hub.domain.chunk.model.PRE_CLAIM_STATUSES`, the pre-claim window."""

    def __init__(self, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(
            f"chunk {chunk_id} is {status.value} — grouping needs a chunk at "
            f"{' or '.join(sorted(s.value for s in PRE_CLAIM_STATUSES))}: "
            "no runner holding it, and no human hold or terminal on it either"
        )
        self.chunk_id = chunk_id
        self.status = status


class ChunksInDifferentProjects(ValueError):
    """A group op named a chunk of another project than the survivor's: a fold never
    carries work across projects, whose chunks are served and delivered apart."""

    def __init__(self, survivor_id: str, chunk_id: str, survivor_project: str, chunk_project: str) -> None:
        super().__init__(
            f"chunk {chunk_id} belongs to project {chunk_project}, but {survivor_id} belongs to "
            f"{survivor_project} — grouping folds chunks of one project only"
        )
        self.survivor_id = survivor_id
        self.chunk_id = chunk_id
        self.survivor_project = survivor_project
        self.chunk_project = chunk_project


class FoldWaitsOnUnseen(Exception):
    """Folding ``folded_chunk_id`` would make the survivor wait on a chunk in a project its grouper does not reach —
    judged under the fold's locks, so a dependency declared while the fold waited is weighed too."""

    def __init__(self, folded_chunk_id: str) -> None:
        super().__init__(f"folding {folded_chunk_id} would wait on a chunk its grouper cannot see")
        self.folded_chunk_id = folded_chunk_id


class FoldWouldCloseCycle(Exception):
    """Folding ``merge_ids`` into ``survivor_id`` would close a cycle in the resulting
    standing dependency graph — refused before any write, a set-level
    question over the whole fold rather than per edge."""

    def __init__(self, survivor_id: str, folded_chunk_ids: list[str]) -> None:
        super().__init__(
            f"folding {', '.join(folded_chunk_ids)} into {survivor_id} would close a cycle "
            "in the standing dependency graph"
        )
        self.survivor_id = survivor_id
        self.folded_chunk_ids = folded_chunk_ids


def _decode_queue_cursor(cursor: str) -> tuple[float, str]:
    """``QueueOrder.page``'s whole cursor format: an effective-position/chunk_id pair."""
    parts = decode_cursor(cursor)
    if (
        len(parts) != 2
        or isinstance(parts[0], bool)
        or not isinstance(parts[0], int | float)
        or not isinstance(parts[1], str)
    ):
        raise MalformedCursor(cursor)
    return float(parts[0]), parts[1]


@domain_model
@dataclass(frozen=True)
class QueueEntry:
    """One paged queue/backlog row — the chunk plus its absolute
    0-based whole-list position, so drained pages read ``0…n-1`` like an unpaginated peek."""

    chunk: Chunk
    position: int


@domain_model
@dataclass(frozen=True)
class QueuePage:
    """A bounded, keyset-paginated page of :meth:`QueueOrder.page` —
    ``next_cursor`` is ``None`` exactly when this page is the last one."""

    entries: list[QueueEntry]
    next_cursor: str | None


@domain_model
@dataclass(frozen=True)
class QueueKeyEntry:
    """One paged member before its chunk is read — its ranking key at its absolute 0-based whole-list position."""

    key: QueueKey
    position: int


@domain_model
@dataclass(frozen=True)
class QueueKeyPage:
    """The page :meth:`QueueRanking.page` computes over ranking keys; ``next_cursor`` is ``None`` exactly when this
    page is the last one."""

    entries: list[QueueKeyEntry]
    next_cursor: str | None

    @property
    def chunk_ids(self) -> list[str]:
        return [entry.key.chunk_id for entry in self.entries]

    def onto(self, records: Mapping[str, Chunk]) -> QueuePage:
        """This page over ``records``, in page order at the same positions and cursor. A member ``records`` does not
        hold is dropped (``bzh:bulk-reconstitution``)."""
        return QueuePage(
            entries=[
                QueueEntry(chunk=records[entry.key.chunk_id], position=entry.position)
                for entry in self.entries
                if entry.key.chunk_id in records
            ],
            next_cursor=self.next_cursor,
        )


class QueuedProjects:
    """The projects whose ready chunks a reorder of the urgencies moves."""

    def __init__(self, facts: IReadChunkFactsRepository, records: IReadChunkRecordRepository) -> None:
        self._facts = facts
        self._records = records

    def moved_by(self, move: OrderMove) -> frozenset[str]:
        """The project of every ready chunk ``move`` moved within the claim order, read once ``move`` has committed."""
        ready = self._records.list_ready(statuses=self._facts.load_live_statuses())
        moved = urgencies_moved(move, {chunk.urgency_id for chunk in ready if chunk.urgency_id is not None})
        return frozenset(
            chunk.project_id for chunk in ready if chunk.urgency_id in moved and chunk.project_id is not None
        )


@domain_model
@dataclass(frozen=True)
class RankedOrder:
    """The order a ranking write left a list in, the live statuses its unit decided on, and the chunks it moved."""

    ordered: list[Chunk]
    statuses: Mapping[str, ChunkStatus]
    moved: list[Chunk]


def _changed_slots(before: Sequence[Chunk], after: Sequence[Chunk]) -> list[Chunk]:
    """Only changed slot occupants: an unchanged neighbour between two swapped chunks never moved."""
    return [new for old, new in zip(before, after, strict=True) if old.chunk_id != new.chunk_id]


def moved_between(before: Sequence[Chunk], after: Sequence[Chunk]) -> list[Chunk]:
    """The fewest chunks whose move alone turns the order ``before`` into ``after`` — two orders of one list — in
    ``after``'s order. Every other chunk keeps its order among the rest, so a chunk others pass has not moved: any
    selection of the list whose own order changed holds one that did."""
    moved = _out_of_place([chunk.chunk_id for chunk in before], [chunk.chunk_id for chunk in after])
    return [chunk for chunk in after if chunk.chunk_id in moved]


def urgencies_moved(move: OrderMove, carried: Collection[UrgencyId]) -> frozenset[UrgencyId]:
    """The urgencies among ``carried`` — those some ready chunk has — whose chunks ``move`` moved past another's: the
    one it moved, or for a whole order the fewest whose move alone makes it. None when the carried ones keep their
    order, so moving an urgency only past ones no ready chunk has moves no chunk."""
    before = [p.urgency_id for p in move.before.live() if p.urgency_id in carried]
    after = [p.urgency_id for p in move.after.live() if p.urgency_id in carried]
    if before == after:
        return frozenset()
    return frozenset({move.moving}) if move.moving is not None else _out_of_place(before, after)


def _out_of_place[Id: str](before: Sequence[Id], after: Sequence[Id]) -> frozenset[Id]:
    """The fewest ids whose move alone turns ``before`` into ``after``, two orders of one set."""
    was = {id_: place for place, id_ in enumerate(before)}
    # The longest run of ``after`` still in its old order stays: ``ends[n]`` is where the best run of ``n + 1`` ends.
    places = [was[id_] for id_ in after]
    ends: list[int] = []
    previous: list[int | None] = []
    for index, place in enumerate(places):
        length = bisect_left(ends, place, key=places.__getitem__)
        previous.append(ends[length - 1] if length else None)
        ends[length : length + 1] = [index]
    stayed: set[int] = set()
    at = ends[-1] if ends else None
    while at is not None:
        stayed.add(at)
        at = previous[at]
    return frozenset(id_ for index, id_ in enumerate(after) if index not in stayed)


def entries_of(ordered: Sequence[Chunk], projects: Collection[str] | None = None) -> list[QueueEntry]:
    """``ordered`` as entries at their whole-order positions, narrowed to the chunks of
    ``projects`` — every chunk when ``None``. Narrowing selects from the ranked order and
    never reranks it (``bzh:ranking-is-per-list``): a kept chunk keeps its position."""
    return [
        QueueEntry(chunk=chunk, position=position)
        for position, chunk in enumerate(ordered)
        if projects is None or chunk.project_id in projects
    ]


#: The verb a list's reorder admits its members by (``bzh:ranking-is-per-list``).
_REORDER_VERB: Mapping[QueueList, ChunkVerb] = {
    QueueList.READY: ChunkVerb.REORDER_READY,
    QueueList.NOT_READY: ChunkVerb.REORDER_BACKLOG,
}


#: The keyed lock each list's ranking decisions serialize on (``bzh:ranking-is-per-list``).
_RANKING_LOCK: Mapping[QueueList, LockKey] = {
    QueueList.READY: READY_RANKING_LOCK,
    QueueList.NOT_READY: BACKLOG_RANKING_LOCK,
}


#: Both lists, for a decision moving a chunk from one into the other: it changes the membership
#: each list's ranking decisions read, so it serializes against both.
BOTH_LISTS: tuple[QueueList, ...] = (QueueList.READY, QueueList.NOT_READY)


def ranking_lock_set(
    transaction: Transaction, lists: Iterable[QueueList], chunks: Iterable[str | None]
) -> LockedTransaction:
    """Graduate ``transaction`` once (``bzh:transaction-graduation``) over the ranking lock of each of
    ``lists`` and the named ``chunks`` (``None`` entries skipped) — every lock the decision takes."""
    named = [chunk_id for chunk_id in chunks if chunk_id is not None]
    return transaction.lock_set(chunks=named, keys=[_RANKING_LOCK[list_] for list_ in lists])


def _other_list(list_: QueueList) -> QueueList:
    return QueueList.NOT_READY if list_ is QueueList.READY else QueueList.READY


class DuplicateReorderIds(ValueError):
    """A whole-order replacement named one chunk twice."""

    def __init__(self) -> None:
        super().__init__("chunk_ids must not repeat")


class SelfAnchoredMove(ValueError):
    """A single-chunk move named the chunk as its own anchor; ``anchor`` names the anchor the refusal reads as."""

    def __init__(self, anchor: str = "after_chunk_id") -> None:
        super().__init__(f"{anchor} must not equal chunk_id")


class EqualPlacementBounds(ValueError):
    """A bounded or gap placement named one chunk as both of its bounds."""

    def __init__(self, chunk_id: str) -> None:
        super().__init__(f"a placement's bounds must name two chunks, both named {chunk_id}")
        self.chunk_id = chunk_id


class PlacementBoundsReversed(Exception):
    """A bounded placement's ``after`` bound ranks behind its ``before`` bound in the list as it stands."""

    def __init__(self, after_id: str, before_id: str) -> None:
        super().__init__(f"chunk {after_id} does not rank ahead of chunk {before_id}")
        self.after_id = after_id
        self.before_id = before_id


class PlacementGapNotAdjacent(Exception):
    """A gap placement's two edges are not neighbours in the list as it stands, the moving chunk set aside:
    a member stands between them. ``None`` names the head (``after_id``) or the tail (``before_id``)."""

    def __init__(self, after_id: str | None, before_id: str | None) -> None:
        after = f"chunk {after_id}" if after_id is not None else "the head"
        before = f"chunk {before_id}" if before_id is not None else "the tail"
        super().__init__(f"{after} and {before} are no longer adjacent")
        self.after_id = after_id
        self.before_id = before_id


class ContradictoryPlacement(ValueError):
    """A placement named both an anchor and the top."""

    def __init__(self) -> None:
        super().__init__("after_chunk_id and to_top name contradictory placements")


@domain_model
@dataclass(frozen=True)
class Placement:
    """Where a chunk lands in the list it enters: right after ``after_chunk_id``, at the head when
    ``to_top``, else at the tail. Naming both is contradictory and cannot be constructed
    (:class:`ContradictoryPlacement`)."""

    after_chunk_id: str | None = None
    to_top: bool = False

    def __post_init__(self) -> None:
        if self.to_top and self.after_chunk_id is not None:
            raise ContradictoryPlacement()


TAIL_PLACEMENT = Placement()


@domain_model
@dataclass(frozen=True)
class PlaceFront:
    """Land the moving chunk at the head of its list."""

    def anchors(self) -> tuple[Chunk, ...]:
        return ()


@domain_model
@dataclass(frozen=True)
class PlaceAfter:
    """Land the moving chunk right after ``anchor``."""

    anchor: Chunk

    def anchors(self) -> tuple[Chunk, ...]:
        return (self.anchor,)


@domain_model
@dataclass(frozen=True)
class PlaceBefore:
    """Land the moving chunk right before ``anchor``."""

    anchor: Chunk

    def anchors(self) -> tuple[Chunk, ...]:
        return (self.anchor,)


@domain_model
@dataclass(frozen=True)
class PlaceBetween:
    """Land the moving chunk anywhere strictly between ``after`` and ``before``, which must rank in that order but
    need not be neighbours: members between them keep their order around it."""

    after: Chunk
    before: Chunk

    def anchors(self) -> tuple[Chunk, ...]:
        return (self.after, self.before)


@domain_model
@dataclass(frozen=True)
class PlaceInGap:
    """Land the moving chunk in the gap between ``after`` (``None``: the head) and ``before`` (``None``: the tail),
    which must be neighbours once the moving chunk is set aside — a strict placement a stale view is refused by."""

    after: Chunk | None
    before: Chunk | None

    def anchors(self) -> tuple[Chunk, ...]:
        return tuple(anchor for anchor in (self.after, self.before) if anchor is not None)


#: Where a single-chunk move lands its chunk within the list it stands in.
type PlacementIntent = PlaceFront | PlaceAfter | PlaceBefore | PlaceBetween | PlaceInGap


class NotInList(Exception):
    """A reorder named a chunk outside the list it ranks (``bzh:ranking-is-per-list``).
    ``actual`` is the other list when the chunk stands there, else ``None``."""

    def __init__(self, chunk_id: str, expected: QueueList, actual: QueueList | None) -> None:
        detail = f"chunk {chunk_id} is not in the {expected.value} list"
        super().__init__(f"{detail} (it is {actual.value})" if actual is not None else detail)
        self.chunk_id = chunk_id
        self.expected = expected
        self.actual = actual

    @classmethod
    def of(cls, chunk_id: str, expected: QueueList, statuses: Mapping[str, ChunkStatus]) -> NotInList:
        """The refusal for ``chunk_id``, naming the other list when its status stands there."""
        status = statuses.get(chunk_id)
        other = _other_list(expected)
        in_other = status is not None and verb_legal_from(_REORDER_VERB[other], status)
        return cls(chunk_id, expected, other if in_other else None)


def replacement_order(
    list_: QueueList, current: Sequence[Chunk], named: Sequence[Chunk], statuses: Mapping[str, ChunkStatus]
) -> list[Chunk]:
    """The whole order a replacement of ``list_`` writes: the ``named`` chunks first, in the order
    named, then every unnamed member in its ``current`` order. Refuses a repeated chunk
    (:class:`DuplicateReorderIds`) before any chunk outside the list (:class:`NotInList`)."""
    named_ids = [chunk.chunk_id for chunk in named]
    if len(set(named_ids)) != len(named_ids):
        raise DuplicateReorderIds()
    by_id = {chunk.chunk_id: chunk for chunk in current}
    for chunk in named:
        if chunk.chunk_id not in by_id:
            raise NotInList.of(chunk.chunk_id, list_, statuses)
    named_set = set(named_ids)
    return [by_id[chunk_id] for chunk_id in named_ids] + [c for c in current if c.chunk_id not in named_set]


def require_anchor_among(
    list_: QueueList, candidates: Sequence[Chunk], after_id: str | None, statuses: Mapping[str, ChunkStatus]
) -> Chunk | None:
    """The member of ``candidates`` — the members of ``list_`` other than the chunk being moved —
    that ``after_id`` names, ``None`` for the top. An anchor outside ``candidates`` is refused
    (:class:`NotInList`). The one anchor lookup a single-chunk reposition and a list-entering landing share."""
    if after_id is None:
        return None
    anchor = next((c for c in candidates if c.chunk_id == after_id), None)
    if anchor is None:
        raise NotInList.of(after_id, list_, statuses)
    return anchor


@domain_model
@dataclass(frozen=True)
class Landing:
    """Where a chunk lands in a list: its explicit ``position``, and ``renormalized`` — the whole-number
    positions to write to the list's members first when bisection exhausted the representable doubles
    (empty when the gap held)."""

    position: float
    renormalized: tuple[tuple[str, float], ...] = ()


class QueueMember(Protocol):
    """What ranking reads of a list member."""

    @property
    def chunk_id(self) -> str: ...
    @property
    def project_id(self) -> str | None: ...
    @property
    def minted_at(self) -> datetime: ...


@domain_model
@dataclass(frozen=True)
class QueueRanking:
    """The ranking inputs of one list's candidates — their newest explicit positions and
    promotion instants — and the order they derive (``bzh:ranking-is-per-list``)."""

    positions: Mapping[str, float]
    promoted_ats: Mapping[str, datetime]

    def effective_position(self, chunk: QueueMember) -> float:
        """A chunk's sort key: its newest explicit position, else its promotion instant,
        else its mint instant. The fallback is a unix timestamp, so a chunk minted long ago
        but promoted late still sorts at the tail rather than mid-queue."""
        explicit = self.positions.get(chunk.chunk_id)
        if explicit is not None:
            return explicit
        promoted_at = self.promoted_ats.get(chunk.chunk_id)
        return promoted_at.timestamp() if promoted_at is not None else chunk.minted_at.timestamp()

    def ordered[Member: QueueMember](self, candidates: Iterable[Member]) -> list[Member]:
        """``candidates`` ascending by effective position, ``chunk_id`` breaking a tie."""
        return sorted(candidates, key=lambda c: (self.effective_position(c), c.chunk_id))

    def tail(self, candidates: Sequence[Chunk]) -> float:
        """The position one past every candidate's effective position; ``0.0`` for none."""
        return max((self.effective_position(c) for c in candidates), default=-1.0) + 1.0

    def page(
        self,
        candidates: Iterable[QueueKey],
        *,
        cursor: str | None,
        limit: int,
        project: str | None = None,
        cursor_is_chunk: bool = False,
    ) -> QueueKeyPage:
        """A keyset page of the ordered candidates after ``cursor``, ``limit`` long, narrowed to ``project``'s chunks
        when one is named, each at its index in the whole order. A cursor carries its chunk's key, so it resumes even
        once that chunk has moved; with ``cursor_is_chunk`` it is the chunk's id alone, which tells nothing of the
        ranks, and resumes at the chunk's rank now — from the top when it has left the list."""
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        keyed = sorted((self.effective_position(c), c.chunk_id, c) for c in candidates)
        after: tuple[float, str] | None = None
        if cursor is not None and cursor_is_chunk:
            after = next(((position, chunk_id) for position, chunk_id, _ in keyed if chunk_id == cursor), None)
        elif cursor is not None:
            after = _decode_queue_cursor(cursor)
        entries: list[QueueKeyEntry] = []
        entry_keys: list[tuple[float, str]] = []
        for index, (effective_position, chunk_id, key) in enumerate(keyed):
            if project is not None and key.project_id != project:
                continue
            if after is not None and (effective_position, chunk_id) <= after:
                continue
            entries.append(QueueKeyEntry(key=key, position=index))
            entry_keys.append((effective_position, chunk_id))
            if len(entries) == limit + 1:
                break
        next_cursor: str | None = None
        if len(entries) > limit:
            last = entry_keys[limit - 1]
            next_cursor = last[1] if cursor_is_chunk else encode_cursor(*last)
        return QueueKeyPage(entries=entries[:limit], next_cursor=next_cursor)

    def project_slots(
        self, current: Sequence[Chunk], projects: frozenset[str], wanted: Sequence[str]
    ) -> dict[str, float]:
        """Assign the controlled slots to ``wanted`` in order. One extra id enters at the tail before
        the permutation. Split ties across the whole list first so the id tie-break cannot move a neighbour."""
        positions = self._positions_of(current)
        writes: dict[str, float] = {}
        if len(set(positions)) != len(positions):
            positions = [float(i) for i in range(len(current))]
            writes.update((c.chunk_id, pos) for c, pos in zip(current, positions, strict=True))
        slots: list[tuple[str | None, float]] = [
            (c.chunk_id, pos) for c, pos in zip(current, positions, strict=True) if c.project_id in projects
        ]
        if len(wanted) > len(slots):
            slots.append((None, positions[-1] + 1.0 if positions else 0.0))
        for chunk_id, (previous, position) in zip(wanted, slots, strict=True):
            if chunk_id != previous:
                writes[chunk_id] = position
        return writes

    def slot_after(self, ordered: Sequence[Chunk], after: Chunk | None) -> float | None:
        """The fractional position landing a chunk right after ``after`` in ``ordered`` (the
        list without the moving chunk) — at the top when ``after`` is ``None``. ``None`` when
        the gap to the next member is exhausted in doubles: the list must be renormalized."""
        return float_slots.slot_after(self._positions_of(ordered), self._index_of(ordered, after), start=0.0)

    def land_after(self, ordered: Sequence[Chunk], after: Chunk | None) -> Landing:
        """The :class:`Landing` right after ``after`` in ``ordered`` (the list without the moving chunk) —
        at the top when ``after`` is ``None``. An exhausted gap renormalizes ``ordered`` to whole numbers
        and lands in the gap that leaves."""
        slot = float_slots.land_after(self._positions_of(ordered), self._index_of(ordered, after), start=0.0)
        renormalized = tuple((c.chunk_id, position) for c, position in zip(ordered, slot.renumbered, strict=False))
        return Landing(slot.position, renormalized)

    def place(
        self,
        list_: QueueList,
        members: Sequence[Chunk],
        moving: Chunk,
        intent: PlacementIntent,
        statuses: Mapping[str, ChunkStatus],
    ) -> Landing:
        """The :class:`Landing` of ``moving`` within ``list_`` by ``intent``, decided over ``members`` (the whole
        list, ``moving`` among them) with ``moving`` set aside. Refuses, in order: a self anchor, equal bounds,
        ``moving`` or an anchor outside the list, reversed bounds, then gap edges that are not neighbours. Bounds on
        equal positions, or a spent stretch, renumber the list first; every other member keeps its order."""
        if any(anchor.chunk_id == moving.chunk_id for anchor in intent.anchors()):
            raise SelfAnchoredMove("a placement anchor")
        if isinstance(intent, PlaceBetween | PlaceInGap):
            ids = [anchor.chunk_id for anchor in intent.anchors()]
            if len(ids) == 2 and ids[0] == ids[1]:
                raise EqualPlacementBounds(ids[0])
        if all(member.chunk_id != moving.chunk_id for member in members):
            raise NotInList.of(moving.chunk_id, list_, statuses)
        others = self.ordered(member for member in members if member.chunk_id != moving.chunk_id)
        index = {member.chunk_id: i for i, member in enumerate(others)}
        for anchor in intent.anchors():
            if anchor.chunk_id not in index:
                raise NotInList.of(anchor.chunk_id, list_, statuses)
        lower, upper = self._bounds_of(intent, index, len(others))
        slot = float_slots.land_between(
            self._positions_of(others),
            lower if lower >= 0 else None,
            upper if upper < len(others) else None,
            start=0.0,
        )
        renormalized = tuple((c.chunk_id, position) for c, position in zip(others, slot.renumbered, strict=False))
        return Landing(slot.position, renormalized)

    @staticmethod
    def _bounds_of(intent: PlacementIntent, index: Mapping[str, int], count: int) -> tuple[int, int]:
        """The indexes in the list without the moving chunk that ``intent`` lands between, ``-1`` for the head and
        ``count`` for the tail; refuses reversed bounds and non-adjacent gap edges."""
        match intent:
            case PlaceFront():
                return -1, 0
            case PlaceAfter(anchor=anchor):
                return index[anchor.chunk_id], index[anchor.chunk_id] + 1
            case PlaceBefore(anchor=anchor):
                return index[anchor.chunk_id] - 1, index[anchor.chunk_id]
            case PlaceBetween(after=after, before=before):
                lower, upper = index[after.chunk_id], index[before.chunk_id]
                if lower > upper:
                    raise PlacementBoundsReversed(after.chunk_id, before.chunk_id)
                return lower, upper
            case PlaceInGap(after=after, before=before):
                lower = index[after.chunk_id] if after is not None else -1
                upper = index[before.chunk_id] if before is not None else count
                if upper != lower + 1:
                    raise PlacementGapNotAdjacent(
                        after.chunk_id if after is not None else None, before.chunk_id if before is not None else None
                    )
                return lower, upper

    def landed(self, chunk_id: str, landing: Landing) -> QueueRanking:
        """This ranking once ``landing`` is written for ``chunk_id``: its renormalized positions, then the chunk's."""
        positions = {**self.positions, **dict(landing.renormalized), chunk_id: landing.position}
        return replace(self, positions=positions)

    def _positions_of(self, ordered: Sequence[Chunk]) -> list[float]:
        return [self.effective_position(c) for c in ordered]

    @staticmethod
    def _index_of(ordered: Sequence[Chunk], after: Chunk | None) -> int | None:
        if after is None:
            return None
        return next(i for i, c in enumerate(ordered) if c.chunk_id == after.chunk_id)


def resolve_landing(
    ranking: QueueRanking,
    list_: QueueList,
    candidates: Sequence[Chunk],
    *,
    chunk_id: str,
    placement: Placement,
    projects: frozenset[str] | None = None,
    statuses: Mapping[str, ChunkStatus],
) -> Landing:
    """The :class:`Landing` of a chunk entering ``list_`` from the other list, among ``candidates``
    (the members it joins, ranked by ``ranking``): the top when ``placement.to_top``, right after
    ``placement.after_chunk_id`` when named, else the tail. A self-anchor is refused
    (:class:`SelfAnchoredMove`) before an anchor outside ``candidates`` (:class:`NotInList`)."""
    if placement.after_chunk_id == chunk_id:
        raise SelfAnchoredMove()
    if projects is not None and (placement.to_top or placement.after_chunk_id is not None):
        current = ranking.ordered(candidates)
        own = [c for c in current if c.project_id in projects]
        anchor = require_anchor_among(list_, own, placement.after_chunk_id, statuses)
        wanted = [c.chunk_id for c in own]
        wanted.insert(0 if anchor is None else wanted.index(anchor.chunk_id) + 1, chunk_id)
        writes = ranking.project_slots(current, projects, wanted)
        return Landing(writes.pop(chunk_id), tuple(writes.items()))
    after = require_anchor_among(list_, candidates, placement.after_chunk_id, statuses)
    if after is None and not placement.to_top:
        return Landing(ranking.tail(candidates))
    return ranking.land_after(ranking.ordered(candidates), after)


def write_positions(
    queue: IWriteChunkQueueRepository,
    list_: QueueList,
    positions: Sequence[tuple[str, float]],
    *,
    at: datetime,
    transaction: LockedTransaction,
) -> None:
    """Write ``positions`` for ``list_`` in ``transaction`` — the one place that picks which store
    write routes a batch: ``not_ready`` through
    :meth:`~winter_fleet.hub.domain.chunk.ports.queue.IWriteChunkQueueRepository.record_backlog_positions`,
    ``ready`` through
    :meth:`~winter_fleet.hub.domain.chunk.ports.queue.IWriteChunkQueueRepository.record_queue_positions`."""
    if list_ is QueueList.NOT_READY:
        queue.record_backlog_positions(positions, at=at, transaction=transaction)
    else:
        queue.record_queue_positions(positions, at=at, transaction=transaction)


def read_ranking(
    queue: IReadChunkQueueRepository, candidates: Sequence[QueueMember], *, transaction: Transaction | None = None
) -> QueueRanking:
    """The explicit positions and promotion instants of ``candidates`` alone — the
    ranking inputs, read bounded by the candidate set (``bzh:live-set-read``), in
    ``transaction`` when one is given."""
    chunk_ids = [c.chunk_id for c in candidates]
    return QueueRanking(
        positions=queue.queue_positions(chunk_ids, transaction=transaction),
        promoted_ats=queue.promoted_ats(chunk_ids, transaction=transaction),
    )


class QueueOrder:
    """Read the ``ready`` queue and the ``not_ready`` list in their orders, each ranked
    independently (``bzh:ranking-is-per-list``)."""

    def __init__(
        self,
        *,
        queue: IReadChunkQueueRepository,
        record: IReadChunkRecordRepository,
        urgency_order: IReadUrgencyOrder,
    ) -> None:
        self._queue = queue
        self._record = record
        self._urgency_order = urgency_order

    def ordered(self, list_: QueueList, *, statuses: Mapping[str, ChunkStatus]) -> list[Chunk]:
        """``list_``'s chunks in order — ascending by effective position, ``chunk_id``
        breaking a same-instant tie. ``statuses`` is the caller's own
        already-derived live fleet statuses (``load_live_statuses()``), never re-derived here."""
        candidates = self.candidates(list_, statuses=statuses)
        return read_ranking(self._queue, candidates).ordered(candidates)

    def page(
        self,
        list_: QueueList,
        *,
        statuses: Mapping[str, ChunkStatus],
        cursor: str | None = None,
        limit: int,
        project: str | None = None,
        cursor_is_chunk: bool = False,
    ) -> QueuePage:
        """``list_``'s chunks, keyset-paginated (:meth:`QueueRanking.page`) and narrowed to ``project``'s when one is
        named; only the page's chunks are reconstituted. Keys, positions and promotion instants read every member
        (``bzh:page-bounded-read``): an absolute position and the keyset order need each one's effective position.
        ``cursor`` is a prior :attr:`QueuePage.next_cursor` read with the same ``cursor_is_chunk``, else raising
        :class:`~winter_fleet.hub.domain.kernel.pagination.MalformedCursor`."""
        keys = self._record.queue_keys(list_, statuses=statuses)
        page = read_ranking(self._queue, keys).page(
            keys, cursor=cursor, limit=limit, project=project, cursor_is_chunk=cursor_is_chunk
        )
        return page.onto(self._record.get_many(page.chunk_ids))

    def ordered_ready(self, *, statuses: Mapping[str, ChunkStatus]) -> list[Chunk]:
        """Ready chunks in queue order — ascending by effective position."""
        return self.ordered(QueueList.READY, statuses=statuses)

    def claim_ordered_ready(self, *, statuses: Mapping[str, ChunkStatus]) -> list[Chunk]:
        """Ready chunks in claim order (:func:`claim_order`): the ranking read plus one read of the urgency order."""
        return claim_order(self.ordered_ready(statuses=statuses), self._urgency_order.order())

    def ordered_not_ready(self, *, statuses: Mapping[str, ChunkStatus]) -> list[Chunk]:
        """``not_ready`` chunks in backlog order — ascending by effective position."""
        return self.ordered(QueueList.NOT_READY, statuses=statuses)

    def candidates(
        self, list_: QueueList, *, statuses: Mapping[str, ChunkStatus], transaction: Transaction | None = None
    ) -> list[Chunk]:
        """``list_``'s members, unranked, read in ``transaction`` when one is given — the one place
        that picks which of the two independently-ranked lists (``bzh:ranking-is-per-list``)
        candidates are read from."""
        if list_ is QueueList.READY:
            return self._record.list_ready(statuses=statuses, transaction=transaction)
        return self._record.list_not_ready(statuses=statuses, transaction=transaction)


class QueueService:
    """Reorder the ``ready`` queue and the ``not_ready`` list, each as its own explicit
    hub-side property, ranked independently (``bzh:ranking-is-per-list``)."""

    def __init__(
        self,
        *,
        queue: IWriteChunkQueueRepository,
        facts: IReadChunkFactsRepository,
        transactions: IHubTransactions,
        clock: IClock,
        order: QueueOrder,
    ) -> None:
        self._queue = queue
        self._facts = facts
        self._transactions = transactions
        self._clock = clock
        self._order = order

    def reorder(
        self, list_: QueueList, chunks: Sequence[Chunk], *, projects: frozenset[str] | None = None
    ) -> RankedOrder:
        """Put the named chunks first, then unnamed members in their current order, within the slots
        held by ``projects`` or the whole list when unrestricted. One unit locks the named chunks and
        the list's ranking, re-reads the list in it, decides with :func:`replacement_order`, and
        writes with the same token (``bzh:write-reestablishes-read``)."""
        with self._transactions.begin() as transaction:
            locked = ranking_lock_set(transaction, [list_], [chunk.chunk_id for chunk in chunks])
            statuses, candidates = self._locked_candidates(list_, locked)
            ranking = read_ranking(self._queue, candidates, transaction=locked)
            current = ranking.ordered(candidates)
            if projects is None:
                ordered = replacement_order(list_, current, chunks, statuses)
                positions = [(chunk.chunk_id, float(position)) for position, chunk in enumerate(ordered)]
            else:
                own = [c for c in current if c.project_id in projects]
                wanted = replacement_order(list_, own, chunks, statuses)
                writes = ranking.project_slots(current, projects, [c.chunk_id for c in wanted])
                positions = list(writes.items())
                ordered = replace(ranking, positions={**ranking.positions, **writes}).ordered(current)
            write_positions(self._queue, list_, positions, at=self._clock.now(), transaction=locked)
        _log.info("queue order replaced", list=list_.value, chunk_ids=[c.chunk_id for c in ordered])
        moved = moved_between(current, ordered) if projects is None else _changed_slots(current, ordered)
        return RankedOrder(ordered, statuses, moved)

    def place(
        self, list_: QueueList, chunk: Chunk, intent: PlacementIntent, *, projects: frozenset[str] | None = None
    ) -> RankedOrder:
        """Place within the slots held by ``projects``, or use a fractional move on the whole list
        when unrestricted. One unit locks the moving chunk, every anchor and the list's ranking, re-reads
        the list in it, decides with :meth:`QueueRanking.place` — a refusal raises before any write — and writes
        the landing with the same token (``bzh:write-reestablishes-read``)."""
        with self._transactions.begin() as transaction:
            anchor_ids = [anchor.chunk_id for anchor in intent.anchors()]
            locked = ranking_lock_set(transaction, [list_], [chunk.chunk_id, *anchor_ids])
            statuses, candidates = self._locked_candidates(list_, locked)
            ranking = read_ranking(self._queue, candidates, transaction=locked)
            members = candidates if projects is None else [c for c in candidates if c.project_id in projects]
            landing = ranking.place(list_, members, chunk, intent, statuses)
            landed = ranking.landed(chunk.chunk_id, landing)
            if projects is None:
                positions = [*landing.renormalized, (chunk.chunk_id, landing.position)]
            else:
                wanted = [c.chunk_id for c in landed.ordered(members)]
                writes = ranking.project_slots(ranking.ordered(candidates), projects, wanted)
                positions = list(writes.items())
                landed = replace(ranking, positions={**ranking.positions, **writes})
            write_positions(self._queue, list_, positions, at=self._clock.now(), transaction=locked)
        _log.info(
            "queue chunk placed",
            list=list_.value,
            chunk_id=chunk.chunk_id,
            placement=type(intent).__name__,
            anchor_chunk_ids=anchor_ids,
            position=landed.effective_position(chunk),
        )
        moving = next(c for c in candidates if c.chunk_id == chunk.chunk_id)
        ordered = landed.ordered(candidates)
        moved = [moving] if projects is None else _changed_slots(ranking.ordered(candidates), ordered)
        return RankedOrder(ordered, statuses, moved)

    def _locked_candidates(
        self, list_: QueueList, transaction: LockedTransaction
    ) -> tuple[dict[str, ChunkStatus], list[Chunk]]:
        """The live statuses and ``list_``'s members, both read in ``transaction``."""
        statuses = self._facts.load_live_statuses(transaction=transaction)
        return statuses, self._order.candidates(list_, statuses=statuses, transaction=transaction)


@domain_model
@dataclass(frozen=True)
class GroupResult:
    """A completed group: the survivor and the status it is left at.

    The status rides along because grouping does not imply ``ready``: folding backlog
    chunks yields a backlog survivor."""

    survivor: Chunk
    status: ChunkStatus
    # The last ``chunk_grouped.id`` this call wrote; ``None`` when ``merge_ids`` resolved to zero targets.
    grouped_id: int | None = None


def require_groupable(chunk_id: str, facts: ChunkFacts) -> ChunkStatus:
    """Refuse a group participant outside :attr:`ChunkVerb.GROUP`'s window with
    :class:`ChunkNotGroupable`; returns the status it is admitted at."""
    status = facts.status()
    if not verb_legal_from(ChunkVerb.GROUP, status):
        raise ChunkNotGroupable(chunk_id, status)
    return status


def require_same_project(survivor: Chunk, targets: Iterable[Chunk]) -> None:
    """Refuse a fold naming a chunk of another project than ``survivor``'s with
    :class:`ChunksInDifferentProjects` — the first such target in ``targets``' order."""
    project = survivor.require_project()
    for target in targets:
        target_project = target.require_project()
        if target_project != project:
            raise ChunksInDifferentProjects(survivor.chunk_id, target.chunk_id, project, target_project)


def merge_targets(survivor_id: str, merge_ids: Sequence[str]) -> list[str]:
    """The chunks a group folds, in first-named order: naming the survivor or one id twice is
    a no-op, not an error."""
    seen: set[str] = set()
    targets: list[str] = []
    for merge_id in merge_ids:
        if merge_id == survivor_id or merge_id in seen:
            continue
        seen.add(merge_id)
        targets.append(merge_id)
    return targets


def plan_group(standing: list[DependencyEdge], survivor_id: str, folded_ids: list[str]) -> FoldEdgePlan:
    """The edge plan folding ``folded_ids`` into ``survivor_id``, refused with
    :class:`FoldWouldCloseCycle` when the resulting standing graph would close a cycle — a
    set-level question over the whole fold, not per edge."""
    plan = plan_fold(standing, survivor_id, folded_ids)
    minted_pairs = [
        (m.dependent_chunk_id, m.prerequisite_chunk_id) for cid in folded_ids for m in plan.mint_by_target[cid]
    ]
    if would_close_a_cycle(plan.remaining, minted_pairs):
        raise FoldWouldCloseCycle(survivor_id, folded_ids)
    return plan


class GroupService:
    """Merge unacquired chunks — ``not_ready`` or ``ready`` — into one surviving chunk,
    carrying each folded chunk's standing dependency edges onto the survivor."""

    def __init__(
        self,
        *,
        work_refs: IWriteChunkWorkRefsRepository,
        dependencies: IWriteChunkDependenciesRepository,
        transactions: IHubTransactions,
        facts: IReadChunkFactsRepository,
        record: IReadChunkRecordRepository,
        clock: IClock,
    ) -> None:
        self._work_refs = work_refs
        self._dependencies = dependencies
        self._transactions = transactions
        self._facts = facts
        self._record = record
        self._clock = clock

    def group(
        self, survivor_id: str, merge_ids: list[str], *, sees: Callable[[str], bool] | None = None
    ) -> GroupResult:
        """Fold ``merge_ids`` into ``survivor_id``; the survivor absorbs their pointers
        and each folded chunk's standing dependency edges. Refused before any
        write when a merge id belongs to another project (:class:`ChunksInDifferentProjects`)
        or the result would close a cycle (:class:`FoldWouldCloseCycle`), and, given the projects its grouper
        ``sees``, when the survivor would wait on a chunk of another (:class:`FoldWaitsOnUnseen`)."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(chunks=[survivor_id, *merge_ids], keys=[DEPENDENCIES_LOCK])
            return self._group(locked, survivor_id, merge_ids, sees)

    def _group(
        self,
        transaction: LockedTransaction,
        survivor_id: str,
        merge_ids: list[str],
        sees: Callable[[str], bool] | None,
    ) -> GroupResult:
        # One read each for the survivor and every merge id.
        ids = [survivor_id, *merge_ids]
        records = self._record.get_many(ids, transaction=transaction)
        facts = self._facts.load_facts_for(ids, transaction=transaction)
        survivor, survivor_status = self._admitted(records, facts, survivor_id)
        targets = [self._admitted(records, facts, merge_id)[0] for merge_id in merge_targets(survivor_id, merge_ids)]
        require_same_project(survivor, targets)
        folded_ids = [t.chunk_id for t in targets]
        plan = plan_group(self._dependencies.list_standing_edges(transaction=transaction), survivor_id, folded_ids)
        if sees is not None:
            self._require_seen_waits(transaction, plan, survivor_id, folded_ids, sees)
        now = self._clock.now()
        for target in targets:
            self._work_refs.add_work_refs(survivor_id, target.work_refs, at=now, transaction=transaction)

        grouped_id: int | None = None
        if targets:
            fold_targets = [
                FoldTarget(
                    chunk_id=target.chunk_id,
                    release=plan.release_by_target[target.chunk_id],
                    mint=plan.mint_by_target[target.chunk_id],
                )
                for target in targets
            ]
            # One call, one transaction across every target — a target's
            # own row can never commit ahead of a sibling's edge release/mint.
            grouped_ids = self._dependencies.record_fold(
                fold_targets, grouped_into=survivor_id, by=FOLD_ACTOR, at=now, transaction=transaction
            )
            grouped_id = grouped_ids[targets[-1].chunk_id]
        _log.info(
            "chunks grouped",
            survivor=survivor_id,
            status=survivor_status.value,
            merged=folded_ids,
            count=len(targets),
        )
        merged = self._record.get(survivor_id, transaction=transaction)
        return GroupResult(
            survivor=merged if merged is not None else survivor, status=survivor_status, grouped_id=grouped_id
        )

    def _require_seen_waits(
        self,
        transaction: LockedTransaction,
        plan: FoldEdgePlan,
        survivor_id: str,
        folded_ids: list[str],
        sees: Callable[[str], bool],
    ) -> None:
        """:class:`FoldWaitsOnUnseen` for the first folded chunk whose wait the survivor would take on a chunk of a
        project ``sees`` refuses."""
        waits = {
            cid: [m.prerequisite_chunk_id for m in plan.mint_by_target[cid] if m.dependent_chunk_id == survivor_id]
            for cid in folded_ids
        }
        prerequisites = self._record.get_many(
            sorted({p for ids in waits.values() for p in ids}), transaction=transaction
        )
        for cid, ids in waits.items():
            for prerequisite_id in ids:
                found = prerequisites.get(prerequisite_id)
                if found is not None and found.project_id is not None and not sees(found.project_id):
                    raise FoldWaitsOnUnseen(cid)

    @staticmethod
    def _admitted(records: dict[str, Chunk], facts: dict[str, ChunkFacts], chunk_id: str) -> tuple[Chunk, ChunkStatus]:
        """``chunk_id``'s locked record and the status :func:`require_groupable` admits it at;
        :class:`ChunkNotFound` for one gone under the lock."""
        chunk = records.get(chunk_id)
        chunk_facts = facts.get(chunk_id)
        if chunk is None or chunk_facts is None:
            raise ChunkNotFound(chunk_id)
        return chunk, require_groupable(chunk_id, chunk_facts)
