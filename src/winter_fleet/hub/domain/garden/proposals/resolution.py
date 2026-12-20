"""Garden-proposal-closure-triggered finding resolutions: delivery-triggered closure,
when the item an accepted proposal minted is delivered, and
the worker-facing read, the findings the accepted, minted
proposals behind a chunk's work items answer. Delivery closure is gated on
:meth:`IReadFindingRepository.has_delivery_for_proposal`
(`blizzard-context:/architecture/crash-correctness/hub.md`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import Chunk, WorkRef
from winter_fleet.hub.domain.garden.findings.model import Finding, IFindingExitResolver, IReadFindingRepository
from winter_fleet.hub.domain.garden.proposals.closure import GardenProposalClosure, IReadGardenProposalClosureRepository
from winter_fleet.hub.domain.garden.proposals.model import GardenProposal, IReadGardenProposalRepository

_log = get_logger("winter_fleet.hub.garden_proposal_resolution")


def resolve_proposal_findings(
    findings: IReadFindingRepository, finding_ids: Sequence[str], *, live_only: bool = False
) -> list[Finding]:
    """`finding_ids` resolved to their loaded `Finding` rows, in `finding_ids`' own
    order, silently dropping an id that no longer resolves; `live_only` additionally
    drops one a delivery cannot close."""
    return ordered_findings(finding_ids, findings.get_many(finding_ids), live_only=live_only)


def ordered_findings(
    finding_ids: Sequence[str], by_id: Mapping[str, Finding], *, live_only: bool = False
) -> list[Finding]:
    """The findings of `by_id` that `finding_ids` names, in `finding_ids`' order, dropping
    an id `by_id` lacks; `live_only` additionally drops one :meth:`Finding.allows` refuses
    `delivered`."""
    rows = (by_id.get(fid) for fid in finding_ids)
    return [f for f in rows if f is not None and (not live_only or f.allows("delivered"))]


@domain_model
@dataclass(frozen=True)
class DeliveryClosure:
    """The findings a delivered item closes to `delivered`, with the note and actor the
    closing facts carry and the proposal they answer."""

    findings: list[Finding]
    note: str
    actor: str
    proposal_id: str


def delivery_closure(
    closure: GardenProposalClosure,
    proposal: GardenProposal,
    by_id: Mapping[str, Finding],
    label: str,
) -> DeliveryClosure | None:
    """What delivering the item displayed as `label` closes: `proposal`'s still-live findings, in its own order,
    delivered on the accepter's behalf (`blizzard-context:/domain/findings-and-proposals.md` §Closing a
    proposal). `None` when `closure` is not the accept that minted the item, or no finding it names is
    still live; the model's own skip (:meth:`Finding.deliver_fact`) leaves the rest as they stand."""
    if not closure.mints_delivery:
        return None
    live = ordered_findings(proposal.findings, by_id, live_only=True)
    if not live:
        return None
    return DeliveryClosure(
        findings=live,
        note=f"delivered by {label}",
        actor=closure.closed_by,
        proposal_id=closure.proposal_id,
    )


class GardenProposalDeliveryResolution:
    """Closes an accepted, minted proposal's still-live findings to `delivered` when its
    own item is delivered — the owning routine's next run is what settles
    them for good."""

    def __init__(
        self,
        *,
        closures: IReadGardenProposalClosureRepository,
        proposals: IReadGardenProposalRepository,
        findings: IReadFindingRepository,
        exits: IFindingExitResolver,
    ) -> None:
        self._closures = closures
        self._proposals = proposals
        self._findings = findings
        self._exits = exits

    def resolve_for_item(self, pointer: WorkRef, *, label: str) -> None:
        """No-op unless `pointer` is the item an accepted, minting closure names — a
        pass, a declined accept, an item from no garden proposal at all, or a proposal
        this method has already closed once (`has_delivery_for_proposal`) all resolve
        nothing. `label` is `pointer` as its source displays it, which the closing note names."""
        closure = self._closures.find_by_item(pointer.source, pointer.ref)
        if closure is None or not closure.mints_delivery:
            return
        if self._findings.has_delivery_for_proposal(closure.proposal_id):
            return
        proposal = self._proposals.get(closure.proposal_id)
        if proposal is None:
            return
        decided = delivery_closure(closure, proposal, self._findings.get_many(proposal.findings), label)
        if decided is None:
            return
        self._exits.deliver(decided.findings, note=decided.note, actor=decided.actor, proposal_id=decided.proposal_id)
        _log.info(
            "delivery-triggered finding closure",
            proposal_id=closure.proposal_id,
            source=pointer.source,
            ref=pointer.ref,
            delivered=len(decided.findings),
        )


class AnsweredFindingsReader:
    """Reads the findings the garden proposals behind `chunk`'s work items answer — the
    worker-facing read a leased chunk can reach its own findings through, sibling to
    :class:`GardenProposalDeliveryResolution`'s write-side walk but read-only and keyed
    off the chunk itself rather than a delivered pointer. Named apart from the module's
    other "resolution" — that word already names the delivery-triggered exit write."""

    def __init__(
        self,
        *,
        closures: IReadGardenProposalClosureRepository,
        proposals: IReadGardenProposalRepository,
        findings: IReadFindingRepository,
    ) -> None:
        self._closures = closures
        self._proposals = proposals
        self._findings = findings

    def resolve_for_chunk(self, chunk: Chunk) -> list[Finding] | None:
        """The findings the proposals behind `chunk`'s work items answer — what a chunk
        answers is owned by `blizzard-context:/domain/findings-and-proposals.md` §Closing a
        proposal: pass or accept. Listed in chunk order (an item first in the chunk ahead of
        one folded in later), each proposal's findings in its own order. `None` when no item
        resolves (see the domain); one closure read and one proposal read serve the whole chunk."""
        closures = self._closures.find_by_items(chunk.work_refs)
        minted = {pointer: c for pointer in chunk.work_refs if (c := closures.get(pointer)) and c.mints_delivery}
        proposals = self._proposals.get_many([c.proposal_id for c in minted.values()])
        ids: list[str] = []
        answered = False
        for pointer in chunk.work_refs:
            closure = minted.get(pointer)
            proposal = proposals.get(closure.proposal_id) if closure is not None else None
            if proposal is None:
                continue
            answered = True
            ids.extend(fid for fid in proposal.findings if fid not in ids)
        if not answered:
            return None
        return resolve_proposal_findings(self._findings, ids)
