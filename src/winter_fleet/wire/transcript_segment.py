"""Transcript segment wire bodies (``epic:transcripts``) — the first wire
projection of #245's normalized turn model onto shipped, hub-stored content.

A record is one shipped **turn-range slice** of a segment; ``seq`` is the lane's
high-water sequence, ``(segment_id, turn_range_start)`` the re-offer dedupe key."""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel

from winter_fleet.foundation.transcripts import TurnKind
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails


class LeaseOwnershipProblem(ProblemDetails[Literal["urn:blizzard:problem:lease-ownership"]]):
    """The caller cannot read another runner's lease segments."""


class ToolCallSegmentView(BaseModel):
    """A tool invocation, structured: what was called, with what input, and what came back."""

    name: str
    input: dict[str, object]
    input_unparsed: str | None
    input_shape: str
    tool_use_id: str | None
    output: str | None
    output_truncated: bool
    # Optional so a row missing this field still validates.
    input_truncated: bool = False
    #: This turn carries ONLY a result for the call `tool_use_id` names, shipped in an earlier
    #: window — a patch onto that earlier call, not new content of its own.
    output_patch: bool = False


class SidechainSegmentView(BaseModel):
    """A subagent's private conversation, nested under the tool call that spawned it, or
    carried on its own ``sidechain`` turn when no spawning call resolved. Recursive: a
    sidechain turn may itself carry a tool call whose own sidechain nests further."""

    agent_id: str | None
    agent_type: str | None
    link: str
    turns: list[TurnSegmentView]
    #: The call that spawned this conversation, when it shipped in an earlier window than the
    #: conversation did — an id, never an index, which a lease read renumbers.
    parent_tool_use_id: str | None = None


class TurnSegmentView(BaseModel):
    """One normalized turn, carried in full. ``index`` is **segment-relative** and producer-minted,
    stable across a segment's batches — EXCEPT under ``sidechain.turns``, where it restarts at 0 within
    that one sidechain, and on a lease transcript read, where it numbers only the turns that read
    returned and slides with the recency window. ``kind`` is closed."""

    index: int
    #: Closed to :data:`TurnKind` — an out-of-vocabulary kind is a hard failure, never a
    #: silent round-trip (`docs/versioning.md`).
    kind: TurnKind
    #: ISO-8601 with an explicit UTC offset, never naive.
    timestamp: str | None
    text: str
    tool: ToolCallSegmentView | None
    thinking_redacted: bool
    sidechain: SidechainSegmentView | None
    truncated: bool


SidechainSegmentView.model_rebuild()


class TranscriptSegmentRecord(BaseModel):
    """One shipped turn-range slice of a segment. ``final=True`` marks the one record
    that closes the segment out. ``record_truncated`` is the runner's own declaration that
    THIS record lost content it would otherwise carry — shrunk, an incomplete source read,
    or (only when neither closes the gap) ``turns`` emptied — distinct from ``rejected``."""

    seq: int
    segment_id: str
    chunk_id: str
    node_id: str
    epoch: int
    spawn_generation: int
    turn_range_start: int
    turn_range_end: int
    final: bool
    # Optional for previous-minor runners; the producing family, distinct from its version.
    harness_id: str | None = None
    normalizer_version: str
    harness_version: str | None
    # Optional for previous-minor runners, exactly as harness_id is.
    model: str | None = None
    effort: str | None = None
    # Optional for previous-minor runners; the worker's working directory, frozen at the segment's open.
    spawn_cwd: str | None = None
    record_truncated: bool = False
    #: Re-ship only: the segment this replaces, which the lease key alone cannot distinguish.
    supersedes: str | None = None
    turns: list[TurnSegmentView]


class TranscriptSegmentBatch(BaseModel):
    """A runner's push of one-or-more buffered transcript records, ordered by ``seq`` —
    the transcript lane's own store-and-forward batch, distinct from the fact lane's
    ``RunnerFactBatch``. Attributed to the runner its bearer token names; the body carries no
    runner id."""

    records: list[TranscriptSegmentRecord]


class TranscriptSegmentAck(WireModel):
    """The hub's per-batch acknowledgement against the transcript lane's high-water mark.

    ``capped`` records are acknowledged and content-dropped, a durable decision never re-adjudicated on
    replay; ``refused`` records, whose lease epoch another holder owns, are acknowledged and never stored."""

    runner_id: str
    high_water: int
    applied: list[int] = []
    already_applied: list[int] = []
    capped: list[int] = []
    refused: list[int] = []


class TranscriptSegmentIndexEntry(WireModel):
    """One segment's metadata row — byte counts and completion state, never turn
    content. ``truncated`` is true iff any record was cap-rejected OR the runner
    itself declared ``record_truncated`` on one, so a consumer can tell an incomplete
    segment from a short one without fetching it."""

    segment_id: str
    node_id: str
    epoch: int
    spawn_generation: int
    turn_range_start: int
    turn_range_end: int
    final: bool
    truncated: bool
    byte_count: int
    harness_id: str | None = None
    normalizer_version: str
    harness_version: str | None
    received_at: str


class TranscriptSegmentIndexView(WireModel):
    """The per-chunk segment discovery read — unreachable content, only what a
    caller needs to then ask for one segment's turns."""

    chunk_id: str
    segments: list[TranscriptSegmentIndexEntry] = []


class TranscriptSegmentContentView(WireModel):
    """One segment's decompressed turns, concatenated across its stored records in
    turn-range order — the lazy per-segment content read."""

    segment_id: str
    final: bool
    truncated: bool
    turns: list[TurnSegmentView] = []


class LeaseTranscriptView(WireModel):
    """A lease's transcript, concatenated across every segment stored under its
    ``(chunk_id, node_id, epoch)`` — every spawn generation, not one. No ``final``: a
    segment's own closes only *that* segment."""

    chunk_id: str
    node_id: str
    epoch: int
    truncated: bool
    turns: list[TurnSegmentView] = []


LEASE_OWNERSHIP: Final = "urn:blizzard:problem:lease-ownership"


TRANSCRIPT_SEGMENT_NOT_FOUND: Final = "urn:blizzard:problem:transcript-segment-not-found"


class TranscriptSegmentNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:transcript-segment-not-found"]]):
    """The chunk holds no transcript segment of that id."""


TRANSCRIPT_OWNER_UNAVAILABLE: Final = "urn:blizzard:problem:transcript-owner-unavailable"


TRANSCRIPT_SEGMENT_PROBLEM_TYPES: frozenset[str] = frozenset(
    {LEASE_OWNERSHIP, TRANSCRIPT_SEGMENT_NOT_FOUND, TRANSCRIPT_OWNER_UNAVAILABLE}
)
