"""Chunk wire shapes: ingest, delete, patch, and lifecycle-verb bodies; the chunk list, detail, and
status views with their history, migration, dependency, and usage parts; hub-advance and delivery
results; and the pass-through work items."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.bounce_causes import BounceCause
from winter_fleet.foundation.chunk_demand import MAX_ENVIRONMENTS_WANTED
from winter_fleet.foundation.chunk_migration import MigrationMode
from winter_fleet.foundation.chunk_status import ChunkDeleteRefusal, ChunkStatus
from winter_fleet.foundation.graph_progress_state import GraphProgressState
from winter_fleet.foundation.migration_source import MigrationSource
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.foundation.wait_kinds import WaitKind
from winter_fleet.foundation.work_items import WorkItemPriority
from winter_fleet.wire.base import ADDED, WireModel
from winter_fleet.wire.decision import DecisionView
from winter_fleet.wire.flow import ChunkFlowPlaceView, FlowFactView
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.question import QuestionView
from winter_fleet.wire.urgency import UrgencyRef
from winter_fleet.wire.vocabulary import OPEN
from winter_fleet.wire.work_source import WorkItemAuthorView


class ChunkNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-found"]]):
    """The named chunk does not exist in the tenant."""


class ChunkNotPausableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-pausable"]]):
    """The chunk cannot be paused in its current state."""


class StaleCheckAttemptProblem(ProblemDetails[Literal["urn:blizzard:problem:stale-check-attempt"]]):
    """The attempted shell check no longer owns the chunk's current node."""


class UnreadableCheckConfigProblem(ProblemDetails[Literal["urn:blizzard:problem:unreadable-check-config"]]):
    """A consistent check plan cannot be produced."""


class NoCurrentNodeProblem(ProblemDetails[Literal["urn:blizzard:problem:no-current-node"]]):
    """The chunk has no current node from which to build an envelope."""


class NoRunContextProblem(ProblemDetails[Literal["urn:blizzard:problem:no-run-context"]]):
    """The chunk has no routine-run context."""


class NoAnsweredProposalProblem(ProblemDetails[Literal["urn:blizzard:problem:no-answered-proposal"]]):
    """The chunk answers no accepted, minted garden proposal."""


class FindingNotInChunkProblem(ProblemDetails[Literal["urn:blizzard:problem:finding-not-in-chunk"]]):
    """The finding is outside the set answered by the chunk."""


class WorkRefModel(BaseModel):
    """One ``{source, ref}`` work ref — ``source`` names a configured
    work source record; ``ref`` is that source's own item token."""

    source: str
    ref: str


class WorkRefView(WireModel):
    """A pointer as the views carry it — the raw pair plus its legible label and browser URL, both
    resolved by the pointer's configured source binding. ``source`` is ``hub`` or the source's id; ``label`` is the
    legible ``{slug}#{ref}``, rendered under the source's current slug; ``web_url`` is its browser-openable address,
    null when no adapter is built for the source; ``label`` then still renders under the current slug."""

    source: str
    ref: str
    label: str | None = None
    web_url: str | None = None


class ChunkIngestRequest(BaseModel):
    """Ingest by source-native token — specific items always, batch fine. Each token is resolved against
    the configured work sources' own grammar: ``{name}:{ref}``, ``{name}#{ref}``, or the item's own URL.
    Tokens only; no pre-resolved ``{source, ref}`` shape travels alongside them."""

    tokens: list[str]
    #: The project to ingest into, by id or slug; ``None`` infers it from the tokens' configured sources.
    project: str | None = None
    #: The urgency the chunk is minted with, by id or slug; ``None`` takes the tenant's default.
    urgency: str | None = None


class ChunkIngestResponse(WireModel):
    """The minted chunk id."""

    chunk_id: str
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None


class ChunkDeleteRequest(BaseModel):
    """Delete a chunk — records who deleted it."""


class ChunkDeleteResponse(BaseModel):
    """The result of one ``DELETE /chunks/{id}`` — the deleted chunk's own id, echoed back."""

    chunk_id: str


class ChunkIngestConflict(ProblemDetails[Literal["urn:blizzard:problem:pointer-already-held"]]):
    """The 409 problem: the pointer is already held by a live chunk. ``source`` is the pointer's source key — ``hub``
    or the source's id — with the source's current ``slug`` and the pointer's ``label`` beside it."""

    existing_chunk_id: str
    source: str
    ref: str
    slug: str | None = None
    label: str | None = None


class ChunkUsageTotalView(WireModel):
    """A chunk's derived usage/cost total, summed over every recorded invocation — never a stored column.
    ``cost_partial`` is ``True`` iff some summed row carries neither a billed nor an estimated amount;
    ``billed_partial`` iff some carries no billed amount, so ``cost_usd`` is then a lower bound of billed
    spend. ``estimated_cost_usd`` is ``None`` iff no row carried one, and never enters ``cost_usd``."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_create_tokens: int
    cost_usd: float
    cost_partial: bool
    estimated_cost_usd: float | None = None
    billed_partial: bool = False

    @classmethod
    def zero(cls) -> ChunkUsageTotalView:
        """The default for a construction site that never sets ``cost`` itself."""
        return cls(
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=0.0,
            cost_partial=False,
            estimated_cost_usd=None,
            billed_partial=False,
        )


class ChunkUsageView(WireModel):
    """One node-step's usage/cost telemetry — one harness invocation's tokens-by-class and
    cost. ``cost_usd`` is ``None`` exactly when no billed figure was
    recorded for this invocation — never fabricated. ``estimated_cost_usd`` is the runner's own reported
    estimate for a subscription invocation, kept apart from ``cost_usd``, ``None`` when none was reported."""

    node_id: str
    epoch: int
    kind: Annotated[UsageKind | Unrecognized, OPEN]
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_create_tokens: int
    cost_usd: float | None
    #: Whether this invocation carries neither a billed nor an estimated cost.
    cost_partial: bool = False
    #: The invocation's own recorded harness identity — ``None`` recorded
    #: and un-backfilled, never a guess from ``model``.
    harness_id: str | None = None
    harness_version: str | None = None
    estimated_cost_usd: float | None = None
    #: The runner that ran the invocation — ``None`` when none was recorded.
    runner_id: str | None = None


class PrView(BaseModel):
    """A repo's PR reference, open or historical according to its containing field."""

    repo: str
    number: int
    url: str


class LandedRepoView(WireModel):
    """One repo's actual merged revision; URL from its PR's or repository record's forge, absent with neither."""

    repo: str
    commit_hash: str
    url: str | None = None


class ChunkRepositoryTargetView(WireModel):
    """One repository's branch for a chunk — the base the chunk starts from and lands into. ``inherited`` when it is
    the repository record's own branch rather than the project link's override. ``captured_at`` is when the chunk
    captured it, at its claim or its first delivery; ``None`` while it is a live preview that a link edit still
    moves."""

    repository_id: str
    repository_slug: str
    base_branch: str
    inherited: bool
    history: Annotated[RepositoryHistory | Unrecognized, OPEN] = RepositoryHistory.ANY
    captured_at: str | None = None


class GraphProgressNodeView(WireModel):
    """One node of a chunk's graph, read against the chunk's visits there."""

    node_id: str
    name: str
    state: Annotated[GraphProgressState | Unrecognized, OPEN]
    executor: Annotated[Executor | Unrecognized, OPEN] | None = None


class ChunkSummary(WireModel):
    """One row of the fleet chunk list — the derived status and current node. ``current_node_name`` is
    the node's human graph name beside the raw ``nd_`` ULID, null when unresolvable.
    ``runner_id``/``workspace_id``/``environment_count`` are **in-progress-only**: a terminal chunk reads
    unrouted even while its route facts stand. ``completed_at`` is the terminal instant, else null."""

    chunk_id: str
    graph_id: str
    status: Annotated[ChunkStatus | Unrecognized, OPEN]
    # The chunk's status is terminal.
    terminal: bool = False
    # A promote would write a promotion: not currently promoted, and the verb is legal from its status.
    promotable: bool = False
    current_node_id: str | None
    current_node_name: str | None = None
    work_refs: list[WorkRefView] = []
    # The chunk's default model preference and effort — what a surface declaring neither
    # inherits. Empty/None is the minted state and means *express no preference*, not "unknown".
    default_model: list[str] = []
    default_effort: str | None = None
    # The chunk's default harness preference — the `default_model` shape.
    default_harnesses: list[str] = []
    runner_id: str | None = None
    # The workspace the chunk's live route claimed in — the routed binding's workspace; `None` when unrouted.
    workspace_id: str | None = None
    # The routed runner's name — not unique, never a key; `None` when the registry holds no such runner.
    runner_name: str | None = None
    # The count of environments the chunk's live route holds — 0 when unrouted; a grouped
    # chunk counts them all, so a per-runner sum does not undercount.
    environment_count: int = 0
    environments_wanted: int = 1
    # The chunk's derived usage/cost total — see ChunkUsageTotalView.
    cost: ChunkUsageTotalView = Field(default_factory=ChunkUsageTotalView.zero)
    # The chunk's derived completion instant — null for every non-terminal status.
    completed_at: str | None = None
    # The chunk's blocked marking — non-None only when it both waits on an
    # unmet prerequisite and this read derives it; null otherwise, regardless of block state.
    blocked: BlockedView | None = None
    #: Whether it waits on an unmet prerequisite in a project the caller cannot see, which ``blocked`` leaves out.
    blocked_elsewhere: Annotated[bool, ADDED] = False
    open_prs: list[PrView] = []
    closed_prs: list[PrView] = []
    awaiting_external_merge: bool = False
    landed_repos: list[LandedRepoView] = []
    landed: bool = False
    #: Repos landed of ``landing_total`` (declared or landed, less no-code) — derived on read, never a status.
    landed_count: int = 0
    landing_total: int = 0
    #: The repos resolved as needing no code — they finish without landing and leave ``landing_total``.
    no_code_repos: list[str] = []
    #: The chunk's place on each flow it holds and has yet to land on; landed and no-code flows are left out.
    flow_places: list[ChunkFlowPlaceView] = []
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None
    #: The pinned graph's name; ``None`` when the graph is unresolvable.
    graph_name: str | None = None
    #: The urgency the chunk carries; ``None`` from a hub that predates it.
    urgency: UrgencyRef | None = None
    #: Every node of the pinned graph start to finish, each read against the chunk's visits: the node it stands on,
    #: its last visit passed or sent back, or unvisited. Empty for a terminal chunk and for an unresolvable graph.
    graph_progress: list[GraphProgressNodeView] = []
    #: The chunk's newest recorded bounce; ``None`` before its first.
    latest_bounce: BounceView | None = None
    #: How many bounces the chunk has recorded.
    bounce_count: int = 0


class BoardDonePolicyView(WireModel):
    """The done-window policy applied to this chunk read."""

    window_seconds: int
    floor: int
    done_since: str


class ChunksPageView(WireModel):
    """``GET /api/chunks``'s own bounded page — ``next_cursor`` is
    ``None`` exactly when this page is the last one."""

    chunks: list[ChunkSummary] = []
    next_cursor: str | None = None
    board_done_policy: BoardDonePolicyView | None = None


class ChunkCountsView(WireModel):
    """``GET /api/chunk-counts`` — the all-time fleet count per derived status, over exactly
    the chunks ``GET /api/chunks`` pages over. One field per chunk status, so a new status is a new field,
    plus ``terminal`` — the count over every terminal status, the hub's judgment of which statuses finish."""

    total: int
    not_ready: int
    ready: int
    running: int
    delivering: int
    waiting_on_human: int
    needs_human: int
    paused: int
    stopped: int
    done: int
    terminal: int
    #: Chunks that derive ``done`` and finished at or after the request's ``done_since``; ``None`` when none was sent.
    done_since: int | None = None


class RouteView(WireModel):
    """A chunk's route — where it is being worked."""

    runner_id: str
    # The routing runner's name — not unique, never a key; `None` when the registry holds no such runner.
    runner_name: str | None = None
    workspace_id: str
    environment_ids: list[str] = []


class ChunkEscalationView(WireModel):
    """An open escalation on a ``needs_human`` chunk — the takeover command(s) for the parked session,
    present only while the escalation is open — a later lease mint, requeue, or completion supersedes it.
    ``wrapped_takeover_command`` is optional, empty when none was composed."""

    epoch: int
    takeover_command: str
    wrapped_takeover_command: str = ""
    cause: str | None = None
    detail: str | None = None


class TransitionView(WireModel):
    """One accepted transition in a chunk's history: the edge a node-step took — origin node, the
    judgement choice that routed it, destination — oldest first on the detail.
    ``from_node_name``/``to_node_name`` are the nodes' human graph names, null when unresolvable.
    ``graph_id``/``graph_name`` name the graph this step happened in, both null on old rows."""

    from_node_id: str | None
    from_node_name: str | None = None
    to_node_id: str
    to_node_name: str | None = None
    choice_name: str | None
    epoch: int
    recorded_at: str
    graph_id: str | None = None
    graph_name: str | None = None
    reason: str | None = None


class MigrationView(WireModel):
    """One cross-graph migration step: the chunk was re-pinned from ``from_graph`` onto
    ``landed_node`` in ``to_graph`` — its own step, never a transition. ``model`` is the
    re-pinned model, null when the chunk kept its own. ``source`` attributes it, and ``epoch``
    records the submitting step's epoch for an authored-edge migration."""

    from_node_id: str | None
    from_node_name: str | None = None
    from_graph_id: str
    from_graph_name: str | None = None
    to_graph_id: str
    to_graph_name: str | None = None
    landed_node_id: str | None = None
    landed_node_name: str | None = None
    choice_name: str | None = None
    model: str | None = None
    source: Annotated[MigrationSource | Unrecognized, OPEN] | None = None
    epoch: int
    recorded_at: str


class RestartView(WireModel):
    """One operator restart (#370, #371): the chunk was forced from ``from_node`` onto ``to_node`` at
    ``epoch``, tearing down whatever attempt was running. Its own step, never a transition — nothing
    judged it. ``graph_id`` is where it landed, a cross-graph move's target, and ``from_graph`` the graph
    it departed, null when it crossed none; ``decision_id`` names the gate decision it closed, or null."""

    from_node_id: str | None = None
    from_node_name: str | None = None
    from_graph_id: str | None = None
    from_graph_name: str | None = None
    to_node_id: str
    to_node_name: str | None = None
    graph_id: str
    graph_name: str | None = None
    epoch: int
    restarted_by: str
    decision_id: str | None = None
    recorded_at: str
    #: The restarter's note to every later session; null when none was left.
    note: str | None = None


class ResolutionView(WireModel):
    """One gate resolution on the chunk: who chose what at the gate on ``node`` at ``epoch``, and their note."""

    decision_id: str
    node_id: str
    node_name: str
    epoch: int
    choice: str
    resolved_by: str
    resolved_at: str
    overrode_red_checks: bool = False
    note: str | None = None


class RequeueView(WireModel):
    """One hub requeue on the chunk. ``requeued_by`` is who requeued it, null when no requeuer is recorded."""

    requeued_at: str
    requeued_by: str | None = None
    note: str | None = None


class RunnerRequeueView(WireModel):
    """One note a person left with a runner's own requeue of the chunk, recorded under the runner that requeued it.
    ``runner_name`` is null when the runner is no longer registered."""

    requeued_at: str
    runner_name: str | None = None
    note: str


class IntendedMigrationView(WireModel):
    """A chunk's standing migration intent — editable at any non-terminal status and
    consulted, never applied eagerly, at the chunk's next transition. ``graph_name`` is resolved
    server-side from the stored ``graph_id``, null when unresolvable. ``node_name`` is the ``forced``
    mode's landing target, null for ``auto``, whose landing is derived at consult time."""

    mode: Annotated[MigrationMode | Unrecognized, OPEN]
    graph_id: str
    graph_name: str | None = None
    node_name: str | None = None


class IntendedMigrationPatch(BaseModel):
    """The intended-migration value a ``ChunkPatchRequest`` carries. ``to_graph`` is a
    graph id, or a name resolved server-side to the newest enabled graph of that name at request time —
    the resolved **id** is stored. ``node`` present selects ``forced``, absent selects ``auto``; there
    is no separate ``mode`` field, so "node supplied under auto" is unrepresentable."""

    to_graph: str
    node: str | None = None


class ArtifactView(WireModel):
    """One entry of a chunk's inline artifact store. ``key`` is ``{node}.{artifact-name}.{epoch}`` —
    append-only, so latest-by-epoch resolution is the reader's. ``content`` carries an **asset**'s text
    verbatim; ``repo``/``branch_name``/``commit_hash`` carry a ``git_commit``'s pinned reference, never
    the code. ``branch_url`` is the branch's forge URL. ``recorded_at`` decodes the id's ULID stamp;
    ``produced_at`` is the stored production time, including the time used for park expiry."""

    key: str
    kind: Annotated[ArtifactKind | Unrecognized, OPEN]
    name: str
    node_id: str
    node_name: str
    epoch: int
    recorded_at: str | None = None
    produced_at: str | None = None
    content: str | None = None
    repo: str | None = None
    branch_name: str | None = None
    commit_hash: str | None = None
    branch_url: str | None = None


class BounceView(WireModel):
    """One recorded delivery kick-back — contention, not failure, and never itself a status.
    ``envelope`` is the raw JSON kick-back payload verbatim."""

    cause: Annotated[BounceCause | Unrecognized, OPEN]
    envelope: str
    recorded_at: str
    #: Whether the turn the bounce ended withdrew its submission from its flows.
    withdrawn: bool = False
    #: Whether the bounce sends the chunk back as routine rework a later step takes up, such as a conflict with its
    #: base, rather than as a failure.
    rework: bool = False


class HubAdvanceResponse(WireModel):
    """The result of one advance request for a chunk parked at a hub command node."""

    chunk_id: str
    #: The chunk's derived status after the call.
    status: Annotated[ChunkStatus | Unrecognized, OPEN]
    #: Always ``False``: the call wakes the hub, which takes the step as a turn on its flows; ``False`` is not a
    #: failure, and not a promise that nothing changed.
    ran: bool
    #: Always ``None``: the call takes no pass.
    outcome_choice: str | None = None
    #: Always ``None``: the call routes nothing.
    to_node_name: str | None = None
    #: Where the visit stands: held by a person, waiting to be submitted, taking its turn, or its place in its flows.
    detail: str = ""


class PendingView(WireModel):
    """A hub node's in-progress poll — whether a chunk parked at a hub node is about to run its
    first attempt or is already mid-poll, and when the next is due. Never itself a status."""

    node_name: str
    next_poll_at: str
    kind: Annotated[WaitKind | Unrecognized, OPEN] = "pending"
    since: str | None = None


class ChunkPauseRequest(BaseModel):
    """Set or clear a chunk's operator pause brake — records who flipped it."""


class ChunkStopRequest(BaseModel):
    """Terminally abandon a chunk — records who stopped it."""


class ChunkPlacementRequest(BaseModel):
    """Where a chunk lands in the list it enters — the optional body of ``POST /api/chunks/{id}/promote`` and
    ``POST /api/chunks/{id}/demote``. ``after_chunk_id`` lands it right after that member of the target list;
    ``to_top`` lands it at the head; neither lands it at the tail. Naming both is ``422``, as is a self-anchor; an
    anchor outside the target list is ``409``."""

    after_chunk_id: str | None = None
    to_top: bool = False


class ChunkCompleteRequest(BaseModel):
    """Manually complete a chunk, from any non-``done`` status — records who completed it."""


class ChunkRestartRequest(BaseModel):
    """Force a chunk onto a node now, on a freshly minted session (#370, #371). ``to_graph`` — a graph
    id or name — moves the chunk onto another graph in the same write; ``node`` names a node on that
    graph, or on the chunk's own when there is none, and omitted means its current node's own name.
    Records who moved it."""

    node: str | None = None
    to_graph: str | None = None
    #: A note binding every later session on the chunk; a blank note is no note.
    note: str | None = None


class ChunkRequeueRequest(BaseModel):
    """The optional body of ``POST /api/chunks/{id}/requeues`` — a ``note`` binding every later session on
    the chunk. No body, or a blank note, is no note."""

    note: str | None = None


class ChunkPatchRequest(BaseModel):
    """The multi-field ``PATCH /chunks/{id}`` body — every field independently optional,
    applied all-or-nothing. ``graph_id``/``model`` mean "leave unchanged" whether omitted or explicitly
    ``null``. ``intended_migration`` *is* nullable, so omitted ("leave unchanged") stays distinguishable
    from explicit ``null`` ("clear it") by the key's presence in the body, never by its value."""

    graph_id: str | None = None
    default_model: list[str] | None = None
    default_effort: str | None = None
    # `None` means "leave unchanged", the `default_model` wire convention.
    default_harnesses: list[str] | None = None
    intended_migration: IntendedMigrationPatch | None = None
    #: The urgency the chunk carries from now on, by id or slug; omitted leaves it, ``null`` is refused.
    urgency: str | None = None
    environments_wanted: int = Field(default=1, ge=1, le=MAX_ENVIRONMENTS_WANTED, strict=True)


class ChunkPatchResponse(WireModel):
    """The result of one ``PATCH /chunks/{id}`` — the chunk's
    editable build properties after the edit, carried together since a PATCH can apply more than
    one at once."""

    chunk_id: str
    environments_wanted: int = 1
    graph_id: str
    default_model: list[str] = []
    default_effort: str | None = None
    default_harnesses: list[str] = []
    intended_migration: IntendedMigrationView | None = None
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None
    #: The urgency the chunk carries; ``None`` from a hub that predates it.
    urgency: UrgencyRef | None = None


class PauseView(BaseModel):
    """An open pause on a chunk — who set it and when, present only while ``paused=True``
    is the newest pause fact. Carried independently of ``status``, so it is present even when ``status``
    reads something other than ``paused``."""

    by: str
    set_at: str


class BlockedView(WireModel):
    """A chunk's blocked marking — present iff a pre-claim dependent (``not_ready`` or
    ``ready``) has a standing dependency edge naming a prerequisite that has not reached ``done``.
    Carried beside ``status``, never a status of its own; names the immediate prerequisite only, with
    no transitive walk to whatever it may itself wait on. Where several prerequisites are unmet at
    once, ``prerequisite_chunk_id`` names the earliest-declared one. The marking is absent when
    nothing is unmet."""

    prerequisite_chunk_id: str
    unmet_count: int = Field(default=1, description="The count of unmet prerequisites, never below 1.")


class ChunkNeighborView(WireModel):
    """One standing-edge neighbor, one hop away. ``status`` is null only for
    the residual race a neighbor's facts fail to resolve — the edge is still drawn,
    unsatisfied, rather than dropped. The neighbor is an immediate one only, with no transitive walk
    beyond it."""

    chunk_id: str
    status: Annotated[ChunkStatus | Unrecognized, OPEN] | None = None
    satisfied: bool


class ChunkNeighborhoodView(BaseModel):
    """A chunk's standing dependency edges one hop each way — both
    ``prerequisites`` and ``dependents`` are always present as lists, empty rather than
    null."""

    prerequisites: list[ChunkNeighborView]
    dependents: list[ChunkNeighborView]


class ChunkDetail(WireModel):
    """The whole chunk aggregate: transition history, inline artifact
    store, and the open escalation."""

    chunk_id: str
    environments_wanted: int = 1
    graph_id: str
    # The pinned graph's name; `None` when the graph could not be resolved.
    graph_name: str | None = None
    # The pinned graph's mint instant; `None` when the graph could not be resolved.
    graph_created_at: str | None = None
    status: Annotated[ChunkStatus | Unrecognized, OPEN]
    current_node_id: str | None
    current_node_name: str | None = None
    latest_epoch: int | None
    work_refs: list[WorkRefView] = []
    # The chunk's default model preference and effort — what a surface declaring neither
    # inherits. Empty/None is the minted state and means *express no preference*, not "unknown".
    default_model: list[str] = []
    default_effort: str | None = None
    # The chunk's default harness preference — the `default_model` shape.
    default_harnesses: list[str] = []
    # The chunk's standing migration intent — non-None iff an `auto` or `forced` intent
    # is set. See IntendedMigrationView.
    intended_migration: IntendedMigrationView | None = None
    #: The urgency the chunk carries; ``None`` from a hub that predates it.
    urgency: UrgencyRef | None = None
    route: RouteView | None = None
    # The operator's per-chunk pause brake — non-None iff currently paused, and carried
    # independently of ``status`` so a gated-and-paused chunk stays legible (see PauseView).
    pause: PauseView | None = None
    #: The chunk's status admits an operator pause.
    pausable: bool = False
    #: The status the chunk derives once a pause settles; its current status where a pause is refused or outranked.
    status_if_paused: Annotated[ChunkStatus | Unrecognized, OPEN] | None = None
    #: The chunk's status admits a completion (it is not already ``done``).
    completable: bool = False
    #: Recorded operator events, independent of the current node and derived status.
    stopped_at: str | None = None
    operator_completed_at: str | None = None
    #: The chunk's status admits deletion (it has never been claimed).
    deletable: bool = False
    #: Why a delete would be refused — its status first, then a standing dependent; ``None`` when it would not.
    delete_refusal: Annotated[ChunkDeleteRefusal | Unrecognized, OPEN] | None = None
    #: A promote would write a promotion: not currently promoted, and the verb is legal from its status.
    promotable: bool = False
    #: The chunk's graph may be re-pinned: unclaimed and never moved off its graph's start.
    graph_editable: bool = False
    #: The chunk's status is terminal.
    terminal: bool = False
    #: The chunk's current node is the graph's reserved terminal.
    current_node_terminal: bool = False
    # The chunk's blocked marking — non-None only when it both waits on an
    # unmet prerequisite and this read derives it; null otherwise, regardless of block state.
    blocked: BlockedView | None = None
    #: Whether it waits on an unmet prerequisite in a project the caller cannot see, which ``blocked`` leaves out.
    blocked_elsewhere: Annotated[bool, ADDED] = False
    # The chunk's standing dependency edges one hop each way — always present, empty lists when it has none.
    neighborhood: ChunkNeighborhoodView = Field(
        default_factory=lambda: ChunkNeighborhoodView(prerequisites=[], dependents=[])
    )
    # The chunk's live gate decision — the open (waiting_on_human) or resolved-but-not-
    # yet-transitioned one.
    decision: DecisionView | None = None
    history: list[TransitionView] = []
    # The chunk's cross-graph migration steps, oldest first — interleaves with
    # ``history`` by ``recorded_at``. Empty for a single-graph chunk.
    migrations: list[MigrationView] = []
    # The chunk's operator restarts, oldest first — who moved the chunk, from
    # where, and to what.
    restarts: list[RestartView] = []
    # The chunk's gate resolutions and hub requeues, oldest first — who resolved or requeued, and their note.
    resolutions: list[ResolutionView] = []
    requeues: list[RequeueView] = []
    # The notes left with the chunk's runner requeues, oldest first — never a hub requeue, so they move no status.
    runner_requeues: list[RunnerRequeueView] = []
    artifacts: list[ArtifactView] = []
    # The chunk's questions, oldest first — open *and* answered, an answered one still
    # carrying its return trail.
    questions: list[QuestionView] = []
    # True while delivery is parked on an open PR not yet merged — a `delivering` detail, not a
    # distinct status; derived on read, never engine-written.
    awaiting_external_merge: bool = False
    open_prs: list[PrView] = []
    closed_prs: list[PrView] = []
    landed_repos: list[LandedRepoView] = []
    #: Each repository the chunk's project links, with the branch the chunk starts from and lands into, by slug.
    repository_targets: list[ChunkRepositoryTargetView] = []
    # The chunk's derived usage/cost total — see ChunkUsageTotalView.
    cost: ChunkUsageTotalView = Field(default_factory=ChunkUsageTotalView.zero)
    # Per-node-step usage history, oldest first.
    usage: list[ChunkUsageView] = []
    # A hub command node's in-progress poll — non-None iff the newest transition enters a hub
    # node and a poll fact is recorded for that visit with no later transition. Never a status.
    pending: PendingView | None = None
    # Informational, never a status (#63): true iff any repo has landed, whether or not delivery has
    # reached its terminal transition — "merged but stuck" reads honestly rather than hiding.
    landed: bool = False
    #: Repos landed of ``landing_total`` (declared or landed, less no-code) — derived on read, never a status.
    landed_count: int = 0
    landing_total: int = 0
    #: The repos resolved as needing no code — they finish without landing and leave ``landing_total``.
    no_code_repos: list[str] = []
    # The chunk's recorded delivery kick-backs, oldest first — informational, never a status:
    # a bounce is contention, not failure.
    bounces: list[BounceView] = []
    escalation: ChunkEscalationView | None = None
    #: The chunk's place on each flow it holds and has yet to land on; landed and no-code flows are left out.
    flow_places: list[ChunkFlowPlaceView] = []
    #: Every fact the chunk's submissions wrote, on every flow, oldest first.
    flow_record: list[FlowFactView] = []
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None


class ChunkDecisionStatusView(WireModel):
    """A live gate decision's identity and resolution — no ``choices``."""

    decision_id: str
    node_id: str
    epoch: int
    resolved_choice: str | None = None
    transitioned: bool = False


class ChunkStatusView(WireModel):
    """One chunk's status, pause, latest epoch, restart epochs, cost, and open decision —
    the slim batch projection ``GET /api/fleet/chunk-statuses`` returns."""

    chunk_id: str
    status: Annotated[ChunkStatus | Unrecognized, OPEN]
    route_runner_id: str | None = None
    route_id: str | None = None
    route_environment_ids: list[str] | None = None
    route_workspace_id: str | None = None
    environments_wanted: int | None = None
    pause: PauseView | None = None
    latest_epoch: int | None = None
    # The epoch of each of the chunk's operator restarts, oldest first.
    restart_epochs: list[int] = []
    cost: ChunkUsageTotalView = Field(default_factory=ChunkUsageTotalView.zero)
    decision: ChunkDecisionStatusView | None = None
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None


class WorkItemEntry(WireModel):
    """One pointer's pass-through work item, vendor-native — title, body, comments, and,
    only when the source has them to give, ``author``/``stated_priority``.
    ``source`` is the pointer's source key — ``hub`` or the source's id — and ``slug`` the source's current slug.
    ``label`` is the legible ``{slug}#{ref}``; ``web_url`` the browser address, null when no adapter is built for the
    source. A per-pointer failure nulls ``title``/``body`` into ``error``."""

    source: str
    ref: str
    slug: str | None = None
    label: str | None = None
    web_url: str | None = None
    #: Whether ``source`` names the hub's own reserved work source rather than a configured one.
    hub_source: bool = False
    fetched_at: str = Field(
        description="When this entry was read from its source, which may be earlier than this response."
    )
    title: str | None = None
    body: str | None = None
    comments: list[str] = []
    error: str | None = None
    author: WorkItemAuthorView | None = None
    stated_priority: Annotated[WorkItemPriority | Unrecognized, OPEN] | None = None


class WorkItemsView(WireModel):
    """A chunk's pass-through work items — one entry per pointer, order preserved.

    Empty when the chunk holds no pointers; a grouped chunk carrying many pointers
    yields one entry per pointer. Contents are never persisted."""

    items: list[WorkItemEntry] = []


class ChunkWorkItemsView(WireModel):
    """Many chunks' pass-through work items, from one bulk read: each resolved chunk's id to its entries, exactly what
    ``GET /api/chunks/{chunk_id}/work-items`` answers for it (comments aside, which are empty unless asked for). A
    chunk id that is unknown or ephemeral is absent, never an error."""

    chunks: dict[str, list[WorkItemEntry]] = {}


class ChunkDependencyDeclareRequest(BaseModel):
    """Declare that CHUNK depends on ``prerequisite_chunk_id``. Records who
    declared it."""

    prerequisite_chunk_id: str


class ChunkDependencyReleaseRequest(BaseModel):
    """Release CHUNK's standing dependency on ``prerequisite_chunk_id``,
    addressed by the ordered pair rather than a minted edge id. Records who released it."""

    prerequisite_chunk_id: str


class ChunkDependencyEdgeView(WireModel):
    """One declared dependency edge — the row a declare or release
    answers with. ``released_at``/``released_by`` are null while the edge stands."""

    dependency_id: str
    dependent_chunk_id: str
    prerequisite_chunk_id: str
    declared_at: str
    declared_by: str
    released_at: str | None = None
    released_by: str | None = None


class DependentNotEditableView(ProblemDetails[Literal["urn:blizzard:problem:dependent-not-editable"]]):
    """The dependent chunk has left its declarable window."""

    chunk_id: str
    chunk_status: Annotated[ChunkStatus | Unrecognized, OPEN]


class DependencyWouldCloseCycleView(ProblemDetails[Literal["urn:blizzard:problem:dependency-would-close-cycle"]]):
    """The 409 problem: declaring this edge would close a cycle in the standing
    dependency graph — a self-edge is among the cycle cases."""

    dependent_chunk_id: str
    prerequisite_chunk_id: str


class NoStandingDependencyView(ProblemDetails[Literal["urn:blizzard:problem:no-standing-dependency"]]):
    """The 409 problem: the release named an ordered pair with no standing edge."""

    dependent_chunk_id: str
    prerequisite_chunk_id: str


class PrerequisiteIsEphemeralView(ProblemDetails[Literal["urn:blizzard:problem:prerequisite-ephemeral"]]):
    """The 409 problem: the named prerequisite is ephemeral — grouped-away or deleted —
    and so not a legal prerequisite."""

    chunk_id: str


CHUNK_NOT_FOUND: Final = "urn:blizzard:problem:chunk-not-found"


CHUNK_NOT_PAUSABLE: Final = "urn:blizzard:problem:chunk-not-pausable"


NO_CURRENT_NODE: Final = "urn:blizzard:problem:no-current-node"
STALE_CHECK_ATTEMPT: Final = "urn:blizzard:problem:stale-check-attempt"
UNREADABLE_CHECK_CONFIG: Final = "urn:blizzard:problem:unreadable-check-config"


NO_RUN_CONTEXT: Final = "urn:blizzard:problem:no-run-context"


NO_ANSWERED_PROPOSAL: Final = "urn:blizzard:problem:no-answered-proposal"


FINDING_NOT_IN_CHUNK: Final = "urn:blizzard:problem:finding-not-in-chunk"


POINTER_ALREADY_HELD: Final = "urn:blizzard:problem:pointer-already-held"


DEPENDENT_NOT_EDITABLE: Final = "urn:blizzard:problem:dependent-not-editable"


DEPENDENCY_WOULD_CLOSE_CYCLE: Final = "urn:blizzard:problem:dependency-would-close-cycle"


PREREQUISITE_EPHEMERAL: Final = "urn:blizzard:problem:prerequisite-ephemeral"


NO_STANDING_DEPENDENCY: Final = "urn:blizzard:problem:no-standing-dependency"


INGEST_TOKEN_UNCLAIMED: Final = "urn:blizzard:problem:ingest-token-unclaimed"


INGEST_EMPTY: Final = "urn:blizzard:problem:ingest-empty"


INGEST_ITEM_PROJECT_MISMATCH: Final = "urn:blizzard:problem:ingest-item-project-mismatch"


CHUNK_NOT_ESCALATED: Final = "urn:blizzard:problem:chunk-not-escalated"


CHUNK_NOT_RESTARTABLE: Final = "urn:blizzard:problem:chunk-not-restartable"


CHUNK_NOT_ROUTED: Final = "urn:blizzard:problem:chunk-not-routed"


CHUNK_NOT_PROMOTABLE: Final = "urn:blizzard:problem:chunk-not-promotable"


CHUNK_NOT_DEMOTABLE: Final = "urn:blizzard:problem:chunk-not-demotable"


CHUNK_NOT_STOPPABLE: Final = "urn:blizzard:problem:chunk-not-stoppable"


CHUNK_NOT_DELETABLE: Final = "urn:blizzard:problem:chunk-not-deletable"


CHUNK_HAS_DEPENDENTS: Final = "urn:blizzard:problem:chunk-has-dependents"


CHUNK_NOT_EDITABLE: Final = "urn:blizzard:problem:chunk-not-editable"


CHUNK_ALREADY_MOVED: Final = "urn:blizzard:problem:chunk-already-moved"


CHUNK_NOT_GROUPABLE: Final = "urn:blizzard:problem:chunk-not-groupable"


CHUNKS_IN_DIFFERENT_PROJECTS: Final = "urn:blizzard:problem:chunks-in-different-projects"


FOLD_WOULD_CLOSE_CYCLE: Final = "urn:blizzard:problem:fold-would-close-cycle"


BLANK_EDIT_VALUE: Final = "urn:blizzard:problem:blank-edit-value"


INVALID_HARNESSES: Final = "urn:blizzard:problem:invalid-harnesses"


class IngestTokenUnclaimedProblem(ProblemDetails[Literal["urn:blizzard:problem:ingest-token-unclaimed"]]):
    """An ingest token no configured work source claims."""


class IngestEmptyProblem(ProblemDetails[Literal["urn:blizzard:problem:ingest-empty"]]):
    """An ingest named no work ref."""


class IngestItemProjectMismatchProblem(ProblemDetails[Literal["urn:blizzard:problem:ingest-item-project-mismatch"]]):
    """A hub item the ingest wraps records a project other than the one the ingest mints into."""


class ChunkNotEscalatedProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-escalated"]]):
    """A requeue targeted a chunk that is not waiting on a human."""


class ChunkNotRestartableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-restartable"]]):
    """A restart targeted a terminal chunk."""


class ChunkNotRoutedProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-routed"]]):
    """A detach targeted a chunk with no live, claimed route."""


class ChunkNotPromotableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-promotable"]]):
    """A promote targeted a never-promoted chunk outside the promotable window."""


class ChunkNotDemotableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-demotable"]]):
    """A demote targeted a chunk that is not resting in the ready lane."""


class ChunkNotStoppableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-stoppable"]]):
    """A stop targeted a chunk that is already done or stopped."""


class ChunkNotDeletableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-deletable"]]):
    """A delete targeted a chunk outside the pre-claim window."""


class ChunkHasDependentsProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-has-dependents"]]):
    """A delete targeted a chunk that is a standing prerequisite for other chunks."""


class ChunkNotEditableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-editable"]]):
    """An edit supplied a field outside that field's editable window."""


class ChunkAlreadyMovedProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-already-moved"]]):
    """A graph re-pin named a chunk that has already moved."""


class ChunkNotGroupableProblem(ProblemDetails[Literal["urn:blizzard:problem:chunk-not-groupable"]]):
    """A group named a chunk outside the pre-claim window."""


class ChunksInDifferentProjectsProblem(ProblemDetails[Literal["urn:blizzard:problem:chunks-in-different-projects"]]):
    """A group named a chunk of another project than the survivor's."""


class FoldWouldCloseCycleProblem(ProblemDetails[Literal["urn:blizzard:problem:fold-would-close-cycle"]]):
    """A group would close a cycle in the standing dependency graph."""


class BlankEditValueProblem(ProblemDetails[Literal["urn:blizzard:problem:blank-edit-value"]]):
    """An edit supplied a value that is blank once trimmed."""


class InvalidHarnessesProblem(ProblemDetails[Literal["urn:blizzard:problem:invalid-harnesses"]]):
    """A harness preference contains a blank or a duplicate."""


NODE_STEP_NOT_FOUND: Final = "urn:blizzard:problem:node-step-not-found"

CHUNK_PROBLEM_TYPES: frozenset[str] = frozenset(
    {
        NODE_STEP_NOT_FOUND,
        CHUNK_NOT_FOUND,
        CHUNK_NOT_PAUSABLE,
        NO_CURRENT_NODE,
        STALE_CHECK_ATTEMPT,
        UNREADABLE_CHECK_CONFIG,
        NO_RUN_CONTEXT,
        NO_ANSWERED_PROPOSAL,
        FINDING_NOT_IN_CHUNK,
        POINTER_ALREADY_HELD,
        DEPENDENT_NOT_EDITABLE,
        DEPENDENCY_WOULD_CLOSE_CYCLE,
        PREREQUISITE_EPHEMERAL,
        NO_STANDING_DEPENDENCY,
        INGEST_TOKEN_UNCLAIMED,
        INGEST_EMPTY,
        INGEST_ITEM_PROJECT_MISMATCH,
        CHUNK_NOT_ESCALATED,
        CHUNK_NOT_RESTARTABLE,
        CHUNK_NOT_ROUTED,
        CHUNK_NOT_PROMOTABLE,
        CHUNK_NOT_DEMOTABLE,
        CHUNK_NOT_STOPPABLE,
        CHUNK_NOT_DELETABLE,
        CHUNK_HAS_DEPENDENTS,
        CHUNK_NOT_EDITABLE,
        CHUNK_ALREADY_MOVED,
        CHUNK_NOT_GROUPABLE,
        CHUNKS_IN_DIFFERENT_PROJECTS,
        FOLD_WOULD_CLOSE_CYCLE,
        BLANK_EDIT_VALUE,
        INVALID_HARNESSES,
    }
)


class NodeStepNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:node-step-not-found"]]):
    """The chunk has no node step run by the session or starting at the instant asked for, or no node step at all."""
