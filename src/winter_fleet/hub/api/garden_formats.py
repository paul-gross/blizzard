"""The garden artifact formats at the app boundary: the published pydantic shapes validate
an artifact's raw JSON, mapping it to the garden domain's own models, and render the one the hub writes
(:class:`~winter_fleet.hub.domain.garden.formats.IGardenFormats`, ``bzh:data-roles``)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import TypeAdapter, ValidationError

from winter_fleet.foundation.roles import collaborator
from winter_fleet.hub.domain.garden.delivery.validation import GardenDeliveryRejected
from winter_fleet.hub.domain.garden.formats import (
    DeferredReviewEntry,
    DeliveredDelta,
    DeliveredReviewFinding,
    FindingAddOp,
    FindingGoneOp,
    FindingObservedOp,
    FindingOp,
    ProposalCandidate,
    ReviewDelta,
    ReviewEntry,
    SettledReviewEntry,
)
from winter_fleet.hub.domain.garden.review.validation import ReviewFindingsRejected
from winter_fleet.hub.domain.kernel.garden_delivery_fault import GardenDeliveryFault
from winter_fleet.wire.finding import (
    AddFindingOp,
    DeferredReviewFindingEntry,
    FindingDelta,
    FixedReviewFindingEntry,
    GoneFindingOp,
    MintedReviewFinding,
    MintedReviewFindingsDelivered,
    NoneDeferredReviewFindingsDelivered,
    ObservedFindingOp,
    RefutedReviewFindingEntry,
    ReviewFindingDelta,
)
from winter_fleet.wire.garden_proposal import GardenProposalCandidate

_PROPOSALS_ADAPTER: TypeAdapter[list[GardenProposalCandidate]] = TypeAdapter(list[GardenProposalCandidate])


@collaborator
@dataclass(frozen=True)
class GardenFormats:
    """Maps validated garden artifact shapes to domain models."""

    def finding_delta(self, artifact_name: str, raw: str) -> DeliveredDelta:
        try:
            wire = FindingDelta.model_validate_json(raw)
        except ValidationError as exc:
            raise GardenDeliveryRejected(
                f"artifact {artifact_name!r} does not match the finding-delta shape: {_summarize(exc)}",
                GardenDeliveryFault.DELTA,
            ) from exc
        return DeliveredDelta(
            scope=wire.scope,
            revisions=dict(wire.revisions),
            measurement=wire.measurement,
            findings=[_finding_op(op) for op in wire.findings],
        )

    def proposal_candidates(self, artifact_name: str, raw: str) -> list[ProposalCandidate]:
        try:
            wire = _PROPOSALS_ADAPTER.validate_json(raw)
        except ValidationError as exc:
            raise GardenDeliveryRejected(
                f"artifact {artifact_name!r} does not match the garden-proposal-candidate shape: {_summarize(exc)}",
                GardenDeliveryFault.PROPOSALS,
            ) from exc
        return [
            ProposalCandidate(ref=c.ref, class_=c.class_, title=c.title, body=c.body, findings=list(c.findings))
            for c in wire
        ]

    def review_delta(self, artifact_name: str, raw: str) -> ReviewDelta:
        try:
            wire = ReviewFindingDelta.model_validate_json(raw)
        except ValidationError as exc:
            raise ReviewFindingsRejected(
                f"artifact {artifact_name!r} does not match the review-finding-delta shape: {_summarize(exc)}"
            ) from exc
        return ReviewDelta(entries=[_review_entry(entry) for entry in wire.entries])

    def review_delivered(self, minted: Sequence[DeliveredReviewFinding]) -> str:
        if not minted:
            return NoneDeferredReviewFindingsDelivered().model_dump_json()
        return MintedReviewFindingsDelivered(
            findings=[MintedReviewFinding(ref=m.ref, finding_id=m.finding_id, scope_slug=m.scope_slug) for m in minted]
        ).model_dump_json()


def _finding_op(op: AddFindingOp | ObservedFindingOp | GoneFindingOp) -> FindingOp:
    if isinstance(op, AddFindingOp):
        return FindingAddOp(class_=op.class_, locus=op.locus, summary=op.summary, introduced=op.introduced, ref=op.ref)
    if isinstance(op, ObservedFindingOp):
        return FindingObservedOp(id=op.id)
    return FindingGoneOp(id=op.id, note=op.note)


def _review_entry(
    entry: DeferredReviewFindingEntry | FixedReviewFindingEntry | RefutedReviewFindingEntry,
) -> ReviewEntry:
    if isinstance(entry, DeferredReviewFindingEntry):
        return DeferredReviewEntry(
            ref=entry.ref,
            severity=entry.severity,
            scope=entry.scope,
            class_=entry.class_,
            locus=entry.locus,
            summary=entry.summary,
        )
    return SettledReviewEntry(ref=entry.ref)


def _summarize(exc: ValidationError) -> str:
    """A short, operator-legible rendering of `exc` — location and message per error,
    never pydantic's own multi-line `str()` with its "further information" links."""
    parts: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error["loc"]) or "<root>"
        parts.append(f"{loc}: {error['msg']}")
    return "; ".join(parts)
