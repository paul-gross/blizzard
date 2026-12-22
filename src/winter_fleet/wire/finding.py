"""Finding wire shapes: the survey and its candidates, the delta and its ops, the review round's delta and entries,
the read views, and the exit requests."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from winter_fleet.foundation.findings import FindingExit, FindingFactKind, FindingSeverity, FindingSource, FindingState
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


def _require_text(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


# A finding's class, locus, and summary are free text, but never empty: a blank one mints a finding no one can read.
NonBlankText = Annotated[str, AfterValidator(_require_text)]


class FindingCandidate(WireModel):
    """A run's survey artifact entry — no id, since identity is minted at delivery (see
    [blizzard-context/domain/findings-and-proposals.md](https://github.com/c5xlabs/winter-fleet-context/blob/master/domain/findings-and-proposals.md)).
    `ref` is stable only within its own submission, so a later node in the same run can
    name it."""

    model_config = ConfigDict(populate_by_name=True)

    ref: str | None = None
    class_: NonBlankText = Field(alias="class")
    locus: NonBlankText
    summary: NonBlankText
    introduced: str | None = None


class AddFindingOp(WireModel):
    """The candidate minus its identity — a delta, not a state (see
    [blizzard-context/domain/findings-and-proposals.md](https://github.com/c5xlabs/winter-fleet-context/blob/master/domain/findings-and-proposals.md))
    — the hub mints the `fin_` id, never the run. Optional `ref` names this addition
    within its own submission, for a proposal in the same delivery to cite."""

    model_config = ConfigDict(populate_by_name=True)

    op: Literal["add"] = "add"
    class_: NonBlankText = Field(alias="class")
    locus: NonBlankText
    summary: NonBlankText
    introduced: str | None = None
    ref: str | None = None


class ObservedFindingOp(WireModel):
    """The finding named by `id` still reproduces — no payload, since it was true when
    recorded and is true now."""

    op: Literal["observed"] = "observed"
    id: str


class GoneFindingOp(WireModel):
    """The run looked and could not find the finding named by `id`. Ordinarily this does
    not close the finding — it flags it for a person — except against a `delivered`
    finding, which it settles to `resolved` outright: a delivery
    already carries a person's own claim that the ground moved."""

    op: Literal["gone"] = "gone"
    id: str
    note: str


FindingOp = Annotated[AddFindingOp | ObservedFindingOp | GoneFindingOp, Field(discriminator="op")]


class FindingDelta(WireModel):
    """A delivered finding list — the scope, the revision read per repository, and the
    routine's measurement, properties of the artifact rather than of any one finding (see
    [blizzard-context/domain/findings-and-proposals.md](https://github.com/c5xlabs/winter-fleet-context/blob/master/domain/findings-and-proposals.md))."""

    scope: str
    revisions: dict[str, str] = {}
    measurement: str | None = None
    findings: list[FindingOp] = []


class FindingSurvey(WireModel):
    """A run's survey artifact — the scope, the revision read per repository, the
    routine's measurement, and every `FindingCandidate` the run saw."""

    scope: str
    revisions: dict[str, str] = {}
    measurement: str | None = None
    candidates: list[FindingCandidate]


class DeferredReviewFindingEntry(BaseModel):
    """A `deferred` entry — a still-open should-fix finding a passing
    review leaves unanswered, the only disposition that mints. Carries the
    `garden/finding-format` `AddFindingOp` fields plus `severity`, all required."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    ref: str
    disposition: Literal["deferred"] = "deferred"
    severity: FindingSeverity
    scope: str
    class_: NonBlankText = Field(alias="class")
    locus: NonBlankText
    summary: NonBlankText


class FixedReviewFindingEntry(BaseModel):
    """A `fixed` entry — the review already settled it; only `ref` is read."""

    model_config = ConfigDict(extra="forbid")

    ref: str
    disposition: Literal["fixed"] = "fixed"


class RefutedReviewFindingEntry(BaseModel):
    """A `refuted` entry — the review already settled it; only `ref` is read."""

    model_config = ConfigDict(extra="forbid")

    ref: str
    disposition: Literal["refuted"] = "refuted"


ReviewFindingEntry = Annotated[
    DeferredReviewFindingEntry | FixedReviewFindingEntry | RefutedReviewFindingEntry,
    Field(discriminator="disposition"),
]


class ReviewFindingDelta(BaseModel):
    """A delivery-lane review round's delta: one entry per finding the round disposed of."""

    model_config = ConfigDict(extra="forbid")

    entries: list[ReviewFindingEntry]


class MintedReviewFinding(BaseModel):
    """One hub finding a review delivery minted: the delta entry's ``ref``, the ``finding_id`` and its scope."""

    model_config = ConfigDict(extra="forbid")

    ref: str
    finding_id: str
    scope_slug: str


class MintedReviewFindingsDelivered(BaseModel):
    """A minting delivery's `review-findings-delivered` content (`review/findings-delivered-format`)."""

    model_config = ConfigDict(extra="forbid")

    outcome: Literal["minted"] = "minted"
    findings: list[MintedReviewFinding] = Field(min_length=1)


class NoneDeferredReviewFindingsDelivered(BaseModel):
    """The `review-findings-delivered` content of a delivery whose delta deferred nothing, so minted nothing."""

    model_config = ConfigDict(extra="forbid")

    outcome: Literal["none-deferred"] = "none-deferred"
    findings: list[MintedReviewFinding] = Field(default_factory=list[MintedReviewFinding], max_length=0)


ReviewFindingsDelivered = Annotated[
    MintedReviewFindingsDelivered | NoneDeferredReviewFindingsDelivered,
    Field(discriminator="outcome"),
]


class FindingView(WireModel):
    """A finding. `state` folds the newest fact's kind to `"live"` for
    `add`/`observed`/`reopened`; `note` is that fact's own note. `source`
    is `"routine"` or `"review"`: a review-sourced finding carries no
    `routine_name`, its own `severity`, and the `raised_by_chunk_id` that raised it."""

    model_config = ConfigDict(populate_by_name=True)

    finding_id: str
    routine_name: str | None = None
    scope_slug: str
    class_: str = Field(alias="class")
    locus: str
    summary: str
    introduced: str | None = None
    introduced_at: str | None = None
    first_observed_at: str | None = None
    live: bool
    state: Annotated[FindingState | Unrecognized, OPEN]
    note: str | None = None
    last_seen_at: str | None
    observed_count: int
    source: Annotated[FindingSource | Unrecognized, OPEN] = FindingSource.ROUTINE
    severity: Annotated[FindingSeverity | Unrecognized, OPEN] | None = None
    raised_by_chunk_id: str | None = None
    #: How an exited finding left; `None` while it has not exited.
    exit: Annotated[FindingExit | Unrecognized, OPEN] | None = None
    #: The id of the project this belongs to; ``None`` where the hub reports none.
    project_id: str | None = None
    #: The project's current slug; ``None`` where the hub reports none.
    project_slug: str | None = None
    #: The project's current display name; ``None`` where the hub reports none.
    project_name: str | None = None


class FindingsPageView(WireModel):
    """``GET /api/findings``'s own bounded page — ``next_cursor`` is
    ``None`` exactly when this page is the last one."""

    findings: list[FindingView] = []
    next_cursor: str | None = None


class FindingFactView(WireModel):
    """One entry in a finding's fact chain, oldest-first."""

    kind: Annotated[FindingFactKind | Unrecognized, OPEN]
    recorded_at: str
    note: str | None = None
    actor: str | None = None
    proposal_id: str | None = None
    superseded_by: str | None = None


class FindingDetailView(FindingView):
    """`GET /api/findings/{finding_id}`'s own response model — adds the
    finding's whole fact chain, oldest-first, atop every `FindingView` field. The list
    read (`GET /api/findings`) returns plain `FindingView` and carries no chain."""

    facts: list[FindingFactView]


class FindingExitRequest(BaseModel):
    """`POST /api/findings/{verb}` — the shared shape for every human-driven exit and
    `reopen` except `supersede`: every finding named exits (or
    reopens) together, one call, carrying the same required note."""

    model_config = ConfigDict(extra="forbid")

    finding_ids: list[str] = Field(min_length=1)
    note: str


class FindingSupersedeRequest(FindingExitRequest):
    """`POST /api/findings/supersede` — `FindingExitRequest` plus the absorbing finding."""

    superseded_by: str


FINDING_NOT_FOUND: Final = "urn:blizzard:problem:finding-not-found"


FINDING_TRANSITION_REFUSED: Final = "urn:blizzard:problem:finding-transition-refused"


FINDING_WRITE_CONTENDED: Final = "urn:blizzard:problem:finding-write-contended"


FINDING_NOTE_REQUIRED: Final = "urn:blizzard:problem:finding-note-required"


DUPLICATE_FINDING: Final = "urn:blizzard:problem:duplicate-finding"


FINDING_SUPERSEDES_ITSELF: Final = "urn:blizzard:problem:finding-supersedes-itself"


ABSORBER_NOT_LIVE: Final = "urn:blizzard:problem:absorber-not-live"


class FindingNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:finding-not-found"]]):
    """The named finding does not exist in the tenant."""


class FindingTransitionRefusedProblem(ProblemDetails[Literal["urn:blizzard:problem:finding-transition-refused"]]):
    """A finding verb was applied to a finding whose state does not allow it."""


class FindingWriteContendedProblem(ProblemDetails[Literal["urn:blizzard:problem:finding-write-contended"]]):
    """A finding verb's write kept losing to concurrent writes."""


class FindingNoteRequiredProblem(ProblemDetails[Literal["urn:blizzard:problem:finding-note-required"]]):
    """A finding verb carried a blank or missing note."""


class DuplicateFindingProblem(ProblemDetails[Literal["urn:blizzard:problem:duplicate-finding"]]):
    """A bulk finding verb named the same finding twice."""


class FindingSupersedesItselfProblem(ProblemDetails[Literal["urn:blizzard:problem:finding-supersedes-itself"]]):
    """A supersede named its own finding as the absorber."""


class AbsorberNotLiveProblem(ProblemDetails[Literal["urn:blizzard:problem:absorber-not-live"]]):
    """A supersede named an absorber that is not itself live."""


FINDING_PROBLEM_TYPES: frozenset[str] = frozenset(
    {
        FINDING_NOT_FOUND,
        FINDING_TRANSITION_REFUSED,
        FINDING_WRITE_CONTENDED,
        FINDING_NOTE_REQUIRED,
        DUPLICATE_FINDING,
        FINDING_SUPERSEDES_ITSELF,
        ABSORBER_NOT_LIVE,
    }
)
