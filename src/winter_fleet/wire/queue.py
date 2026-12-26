"""Ready-queue and backlog wire shapes: the entries, whole-order responses, and pages; the peek, replace, position
and placement requests; and the chunk group request and response."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from winter_fleet.foundation.claim_pass_reason import ClaimPassReason
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import ADDED, WireModel
from winter_fleet.wire.chunk import BlockedView, WorkRefModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.runner import RunnerCapability
from winter_fleet.wire.urgency import UrgencyRef
from winter_fleet.wire.vocabulary import OPEN, ToleratedRequestVocabulary


class RepositoryTarget(WireModel):
    """One repository a chunk's project links, with the branch the chunk starts from and lands into. A runner matches a
    worktree's origin against ``owner`` and ``repo``. ``inherited`` when the branch is the record's, not the link's."""

    repository_id: str
    repository_slug: str
    owner: str
    repo: str
    base_branch: str
    inherited: bool
    history: Annotated[RepositoryHistory | Unrecognized, OPEN] = RepositoryHistory.ANY


class QueuePeekEntry(WireModel):
    """One ready chunk, in queue order."""

    chunk_id: str
    graph_id: str
    position: int
    environments_wanted: int = 1
    work_refs: list[WorkRefModel] = []
    # The chunk's blocked marking — see BlockedView.
    blocked: BlockedView | None = None
    #: Whether it waits on an unmet prerequisite in a project the caller cannot see, which ``blocked`` leaves out.
    blocked_elsewhere: Annotated[bool, ADDED] = False
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None
    #: The urgency the chunk carries; ``None`` from a hub that predates it.
    urgency: UrgencyRef | None = None
    #: The chunk's repository targets, named by the matched peek alone; ``None`` otherwise and from an older hub.
    repository_targets: list[RepositoryTarget] | None = None
    shell_node: bool = False


class QueuePeekResponse(WireModel):
    """The ready queue's whole order, unpaginated."""

    entries: list[QueuePeekEntry] = []


# An alias, not the bare union: FastAPI adds every enum a field's union names to the document as a component, and a
# tolerated request field's schema is a plain string.
type PeekPolicy = QueueMatchPolicy | Unrecognized


class QueuePeekRequest(BaseModel):
    """The matched fleet peek's own request body — ``POST /api/fleet/queue/peek``. Carries
    the calling runner's capability snapshot and queue policy; never a ``runner_id``,
    since the matched verb answers for the authenticated principal alone. ``policy="hold"``
    stops at an unusable head; any other value, including an unrecognized one, is pass-over."""

    capabilities: list[RunnerCapability] = []
    shell_checks: bool = False
    #: Offer only a current shell node. Capabilities still describe every reachable agent lineage.
    shell_only: bool = False
    policy: Annotated[PeekPolicy, ToleratedRequestVocabulary("Policy")] = QueueMatchPolicy.PASS_OVER
    #: Narrows the peek to these projects of the runner's declaration, each by the entry as declared or the id it
    #: resolved to, and — under ``policy="hold"`` — holds per project rather than across them. ``None`` peeks every
    #: project the runner serves; an empty list offers nothing.
    projects: list[str] | None = None
    #: The runner prepares at the targets the peek names; without it, no chunk with a link's own branch is offered.
    repository_targets: bool = False


class NextClaimEntry(WireModel):
    """One ready chunk a runner's walk reaches, at its place in claim order."""

    chunk_id: str
    graph_id: str
    #: The chunk's index in the whole ready queue's claim order.
    position: int
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None
    #: The urgency the chunk carries; ``None`` where it carries none.
    urgency: UrgencyRef | None = None


class NextClaimPassedEntry(NextClaimEntry):
    """One chunk the walk passed, with why; a blocked one names the first prerequisite of its marking and the count."""

    reason: Annotated[ClaimPassReason | Unrecognized, OPEN]
    prerequisite: str | None = None
    prerequisite_count: int = 0


class NextClaimScenario(WireModel):
    """One runner's next claim walked under one assumption about the targets it prepares at: the same fields the
    next-claim response carries for its own account, plus ``excluded``, the chunks ahead of ``next`` the runner is
    never offered under that assumption."""

    next: NextClaimEntry | None = None
    passed: list[NextClaimPassedEntry] = []
    passed_total: int = 0
    unserved: int = 0
    if_holding: NextClaimEntry | None = None
    held_at: list[NextClaimPassedEntry] = []
    excluded: int = 0


class NextClaimResponse(WireModel):
    """``GET /api/runners/{runner_id}/next-claim`` — the hub's best account of what one runner reaches for next, walked
    from what the hub holds of it, assuming it prepares at the repository targets a peek names: ``next`` under
    pass-over with the chunks ``passed`` before it (at most twenty, ``passed_total`` counting all), ``if_holding``
    under a per-project hold with the head each served project's hold stops at (``held_at``), and ``unserved``, the
    chunks ahead of ``next`` of projects the runner does not reach. ``without_repository_targets`` is the same account
    for a runner that prepares at no targets, never offered a chunk targeting a project link's own branch; ``None``
    where the hub does not report it."""

    next: NextClaimEntry | None = None
    passed: list[NextClaimPassedEntry] = []
    passed_total: int = 0
    unserved: int = 0
    if_holding: NextClaimEntry | None = None
    held_at: list[NextClaimPassedEntry] = []
    without_repository_targets: NextClaimScenario | None = None


class QueuePageView(WireModel):
    """``GET /api/queue``'s own bounded page: ``next_cursor`` is
    ``None`` on the last page; ``position`` is each entry's whole-order index, not page-local."""

    entries: list[QueuePeekEntry] = []
    next_cursor: str | None = None


class QueueReplaceRequest(BaseModel):
    """Idempotent whole-order replacement of the ready queue — ``PUT /api/queue``.

    ``chunk_ids`` is the desired order, front to back; each must name a ready chunk
    (``409``) and not repeat (``422``). An unnamed ready chunk is appended, order kept."""

    chunk_ids: list[str]


class QueuePositionRequest(BaseModel):
    """Single-chunk fractional reposition — ``POST /api/queue/position``.

    ``after_chunk_id=null`` moves ``chunk_id`` to the top, otherwise immediately after
    the named chunk. Both must be ready (``409``); a self-anchor is ``422``."""

    chunk_id: str
    after_chunk_id: str | None


class FrontPlacement(BaseModel):
    """Land the chunk at the head of its list."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["front"]


class AfterPlacement(BaseModel):
    """Land the chunk right after ``anchor_chunk_id``."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["after"]
    anchor_chunk_id: str


class BeforePlacement(BaseModel):
    """Land the chunk right before ``anchor_chunk_id``."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["before"]
    anchor_chunk_id: str


class BetweenPlacement(BaseModel):
    """Land the chunk strictly between two bounds that rank in that order but need not be neighbours; reversed
    bounds are ``409``, one chunk named as both ``422``."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["between"]
    after_chunk_id: str
    before_chunk_id: str


class GapPlacement(BaseModel):
    """Land the chunk in the gap between two neighbours — ``after_chunk_id=null`` is the head, ``before_chunk_id=null``
    the tail. A gap whose edges are no longer neighbours, the moving chunk set aside, is ``409`` and nothing moves."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["gap"]
    after_chunk_id: str | None
    before_chunk_id: str | None


PlacementForm = Annotated[
    FrontPlacement | AfterPlacement | BeforePlacement | BetweenPlacement | GapPlacement, Field(discriminator="kind")
]


class PlacementRequest(BaseModel):
    """Single-chunk placement — ``POST /api/queue/placement`` and ``POST /api/backlog/placement``.

    ``placement`` names one form by ``kind``; each form carries only its own anchors. Every named chunk must stand in
    the route's list (``409``); the chunk named as its own anchor is ``422``."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    placement: PlacementForm


class BacklogPeekEntry(WireModel):
    """One ``not_ready`` chunk, in backlog order."""

    chunk_id: str
    graph_id: str
    position: int
    environments_wanted: int = 1
    work_refs: list[WorkRefModel] = []
    # The chunk's blocked marking — see BlockedView.
    blocked: BlockedView | None = None
    #: Whether it waits on an unmet prerequisite in a project the caller cannot see, which ``blocked`` leaves out.
    blocked_elsewhere: Annotated[bool, ADDED] = False
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None
    #: The urgency the chunk carries; ``None`` from a hub that predates it.
    urgency: UrgencyRef | None = None


class BacklogPeekResponse(WireModel):
    """The ``not_ready`` list's whole order, unpaginated."""

    entries: list[BacklogPeekEntry] = []


class BacklogPageView(WireModel):
    """``GET /api/backlog``'s own bounded page: ``next_cursor``
    is ``None`` on the last page; ``position`` is each entry's whole-order index, not page-local."""

    entries: list[BacklogPeekEntry] = []
    next_cursor: str | None = None


class BacklogReplaceRequest(BaseModel):
    """Idempotent whole-order replacement of the backlog — ``PUT /api/backlog``.

    ``chunk_ids`` is the desired order, front to back; each must name a ``not_ready``
    chunk (``409``) and not repeat (``422``). An unnamed chunk is appended, order kept."""

    chunk_ids: list[str]


class BacklogPositionRequest(BaseModel):
    """Single-chunk fractional reposition — ``POST /api/backlog/position``.

    ``after_chunk_id=null`` moves ``chunk_id`` to the top, otherwise immediately after
    the named chunk. Both must be ``not_ready`` (``409``); a self-anchor is ``422``."""

    chunk_id: str
    after_chunk_id: str | None


class ChunkGroupRequest(BaseModel):
    """Merge unacquired chunks into one.

    ``merge_chunk_ids`` fold into the path's survivor, which absorbs the union of their
    work refs. Self-references and duplicates are ignored; a non-ready member is ``409``."""

    merge_chunk_ids: list[str]


class ChunkGroupResponse(WireModel):
    """The survivor chunk after a group — its id and the union of work refs it carries."""

    chunk_id: str
    work_refs: list[WorkRefModel] = []
    merged_chunk_ids: list[str] = []


NOT_IN_LIST: Final = "urn:blizzard:problem:not-in-list"


SELF_ANCHORED_MOVE: Final = "urn:blizzard:problem:self-anchored-move"


CONTRADICTORY_PLACEMENT: Final = "urn:blizzard:problem:contradictory-placement"


DUPLICATE_REORDER_IDS: Final = "urn:blizzard:problem:duplicate-reorder-ids"


EQUAL_PLACEMENT_BOUNDS: Final = "urn:blizzard:problem:equal-placement-bounds"


PLACEMENT_BOUNDS_REVERSED: Final = "urn:blizzard:problem:placement-bounds-reversed"


PLACEMENT_GAP_NOT_ADJACENT: Final = "urn:blizzard:problem:placement-gap-not-adjacent"


class NotInListProblem(ProblemDetails[Literal["urn:blizzard:problem:not-in-list"]]):
    """A reorder named a chunk outside the list it ranks."""


class SelfAnchoredMoveProblem(ProblemDetails[Literal["urn:blizzard:problem:self-anchored-move"]]):
    """A single-chunk reorder named the chunk as its own anchor."""


class ContradictoryPlacementProblem(ProblemDetails[Literal["urn:blizzard:problem:contradictory-placement"]]):
    """A placement named both an anchor and the top."""


class DuplicateReorderIdsProblem(ProblemDetails[Literal["urn:blizzard:problem:duplicate-reorder-ids"]]):
    """A whole-order replacement named one chunk twice."""


class EqualPlacementBoundsProblem(ProblemDetails[Literal["urn:blizzard:problem:equal-placement-bounds"]]):
    """A bounded or gap placement named one chunk as both of its bounds."""


class PlacementBoundsReversedProblem(ProblemDetails[Literal["urn:blizzard:problem:placement-bounds-reversed"]]):
    """A bounded placement's bounds do not rank in the order named in the list as it stands."""


class PlacementGapNotAdjacentProblem(ProblemDetails[Literal["urn:blizzard:problem:placement-gap-not-adjacent"]]):
    """A gap placement's edges are no longer neighbours in the list as it stands; nothing moved."""


QUEUE_PROBLEM_TYPES: frozenset[str] = frozenset(
    {
        NOT_IN_LIST,
        SELF_ANCHORED_MOVE,
        CONTRADICTORY_PLACEMENT,
        DUPLICATE_REORDER_IDS,
        EQUAL_PLACEMENT_BOUNDS,
        PLACEMENT_BOUNDS_REVERSED,
        PLACEMENT_GAP_NOT_ADJACENT,
    }
)
