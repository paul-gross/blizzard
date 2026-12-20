"""Garden-proposal closure — the two verbs that end a proposal's life:
**pass** (considered and declined, with a reason) and **accept** (agreed, minting a
linked hub work item by default). Closure is terminal, mirroring
:class:`~winter_fleet.foundation.work_items.WorkItemClosure`. Takes an already-loaded
:class:`~winter_fleet.hub.domain.garden.proposals.model.GardenProposal` (``bzh:domain-takes-objects``)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn, Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.garden_proposals import GardenProposalClosureKind, GardenProposalItemOutcome
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import HubWorkItem, WorkItemAuthor, WorkRef
from winter_fleet.hub.domain.garden.findings.model import Finding
from winter_fleet.hub.domain.garden.proposals.model import (
    GardenProposal,
    GardenProposalAlreadyClosed,
    GardenProposalState,
    GardenProposalVerb,
    garden_proposal_lock,
    garden_proposal_state,
    verb_legal_from,
)
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.urgency.chain import URGENCY_FIELD
from winter_fleet.hub.domain.urgency.model import StatedUrgency, require_live
from winter_fleet.hub.domain.work_items.editing import WorkItemEditService


@domain_model
@dataclass(frozen=True)
class GardenProposalClosure:
    """One garden proposal's closing record — a pass or an accept, either way terminal."""

    proposal_id: str
    closure: GardenProposalClosureKind
    reason: str | None
    closed_by: str
    closed_at: datetime
    item_outcome: GardenProposalItemOutcome | None
    source: str | None
    ref: str | None

    @property
    def state(self) -> GardenProposalState:
        """The state this closure puts its proposal in."""
        return garden_proposal_state(self.closure, self.item_outcome)

    @property
    def mints_delivery(self) -> bool:
        """Whether delivering the item this closure names reaches its proposal — true only
        for an accept that minted that item."""
        return verb_legal_from(self.state, GardenProposalVerb.DELIVER)

    @classmethod
    def passing(
        cls,
        proposal: GardenProposal,
        existing: GardenProposalClosure | None,
        *,
        reason: str,
        by: str,
        at: datetime,
    ) -> GardenProposalClosure:
        """The passed closure for `proposal`, its reason stored stripped. Refuses a closed
        proposal first (:class:`GardenProposalAlreadyClosed`), as every verb on a closed
        proposal does, then a blank reason (:class:`GardenProposalPassReasonRequired`)."""
        proposal.require_legal(GardenProposalVerb.PASS, existing)
        text = reason.strip()
        if not text:
            raise GardenProposalPassReasonRequired()
        return cls(
            proposal_id=proposal.proposal_id,
            closure=GardenProposalClosureKind.PASSED,
            reason=text,
            closed_by=by,
            closed_at=at,
            item_outcome=None,
            source=None,
            ref=None,
        )

    @classmethod
    def accepted_declining(
        cls,
        proposal: GardenProposal,
        existing: GardenProposalClosure | None,
        *,
        reason: str | None,
        body: str | None,
        by: str,
        at: datetime,
        urgency: StatedUrgency | None = None,
    ) -> GardenProposalClosure:
        """The closure of an accept that mints no item. Refuses a closed proposal first, then a
        `body` override or a stated `urgency` (:class:`GardenProposalMintFieldWithoutMint`) —
        what only a minted item could carry, so the key is never resolved. The reason is
        optional: stored stripped, a blank one as none."""
        proposal.require_legal(GardenProposalVerb.ACCEPT, existing)
        if body is not None:
            raise GardenProposalMintFieldWithoutMint(proposal.proposal_id, "body")
        if urgency is not None:
            raise GardenProposalMintFieldWithoutMint(proposal.proposal_id, "urgency")
        return cls(
            proposal_id=proposal.proposal_id,
            closure=GardenProposalClosureKind.ACCEPTED,
            reason=accept_reason(reason),
            closed_by=by,
            closed_at=at,
            item_outcome=GardenProposalItemOutcome.DECLINED,
            source=None,
            ref=None,
        )

    @classmethod
    def accepted_minting(cls, accept: MintingAccept, item: HubWorkItem, *, by: str) -> GardenProposalClosure:
        """The closure of an accept that minted `item`, stamped at the item's own
        creation."""
        return cls(
            proposal_id=accept.proposal_id,
            closure=GardenProposalClosureKind.ACCEPTED,
            reason=accept.reason,
            closed_by=by,
            closed_at=item.created_at,
            item_outcome=GardenProposalItemOutcome.MINTED,
            source=item.source,
            ref=item.ref,
        )


@domain_model
@dataclass(frozen=True)
class MintingAccept:
    """What an accept that mints an item writes: the item's title and composed body, and
    the closure's normalized reason."""

    proposal_id: str
    title: str
    body: str
    reason: str | None

    @classmethod
    def of(
        cls,
        proposal: GardenProposal,
        existing: GardenProposalClosure | None,
        *,
        reason: str | None,
        body: str | None,
        findings: Sequence[Finding],
    ) -> MintingAccept:
        """Refuses a closed proposal; otherwise the item takes `body` when given, else the
        proposal's own, wrapped with `findings` (:func:`compose_minted_body`)."""
        proposal.require_legal(GardenProposalVerb.ACCEPT, existing)
        return cls(
            proposal_id=proposal.proposal_id,
            title=proposal.title,
            body=compose_minted_body(body if body is not None else proposal.body, findings),
            reason=accept_reason(reason),
        )


def accept_reason(reason: str | None) -> str | None:
    """An accept's optional reason, stripped; a blank one reads as no reason."""
    if reason is None:
        return None
    return reason.strip() or None


@domain_model
@dataclass(frozen=True)
class AcceptedGardenProposal:
    """The result of accepting a garden proposal — the closure record, plus the minted
    item's chunk id when acceptance minted one."""

    closure: GardenProposalClosure
    chunk_id: str | None


class GardenProposalMintFieldWithoutMint(ValueError):
    """An accept declining to mint named a `body` override or an `urgency` — each is the
    minted item's, so an accept minting nothing can never carry it."""

    def __init__(self, proposal_id: str, field: str) -> None:
        super().__init__(f"accepting garden proposal {proposal_id} without minting takes no {field}")
        self.proposal_id = proposal_id
        self.field = field


class GardenProposalPassReasonRequired(ValueError):
    """A pass named no reason — passing wants one more than accepting does, since it is
    the note that stops a later run raising the same response as though it were new."""

    def __init__(self) -> None:
        super().__init__("passing a garden proposal requires a reason")


# --- Repository seams (I-prefix, read/write split — bzh:repository-split) ----


class IReadGardenProposalClosureRepository(Protocol):
    """Read-only garden-proposal-closure access."""

    def get(self, proposal_id: str, *, transaction: Transaction | None = None) -> GardenProposalClosure | None:
        """`proposal_id`'s closure, or `None` while open — read in `transaction` when one is given
        (``bzh:transaction-participation``)."""
        ...

    def get_many(self, proposal_ids: Sequence[str]) -> dict[str, GardenProposalClosure]:
        """Every closure among `proposal_ids`, keyed by `proposal_id` — a proposal with
        no closure is simply absent, read in one batch."""
        ...

    def find_by_item(self, source: str, ref: str) -> GardenProposalClosure | None:
        """The accepted closure that minted `(source, ref)`'s item, or `None` when no
        closure names that pointer — a pass or a declined accept, or simply no closure at
        all (reaching the proposal a delivered item answers)."""
        ...

    def find_by_items(self, pointers: Sequence[WorkRef]) -> dict[WorkRef, GardenProposalClosure]:
        """`find_by_item`'s batched sibling (`bzh:bulk-reconstitution`) — the minted closure
        per pointer, keyed by pointer; a pointer no closure names is simply absent."""
        ...


class IWriteGardenProposalClosureRepository(IReadGardenProposalClosureRepository, Protocol):
    """Read-write garden-proposal-closure access — the pass, accept-declining-to-mint, and
    accept-with-mint writes."""

    def record_pass(
        self, proposal_id: str, *, reason: str, closed_by: str, at: datetime, transaction: LockedTransaction
    ) -> bool:
        """Insert the passed closure row in `transaction`, which holds :func:`garden_proposal_lock`. Returns
        ``False`` and writes nothing when `proposal_id` already carries a closure — insert-if-absent."""
        ...

    def record_accept_decline(
        self, proposal_id: str, *, reason: str | None, closed_by: str, at: datetime, transaction: LockedTransaction
    ) -> bool:
        """Insert the accepted-declining-to-mint closure row in `transaction`, which holds
        :func:`garden_proposal_lock`. Returns ``False`` and writes nothing when `proposal_id` already carries a
        closure — insert-if-absent."""
        ...

    def record_accept_mint(
        self,
        proposal_id: str,
        *,
        pointer: WorkRef,
        reason: str | None,
        closed_by: str,
        at: datetime,
        transaction: LockedTransaction,
    ) -> bool:
        """Insert the accepted-and-minted closure row naming ``pointer``, the item the accept mints, in
        `transaction`, which holds :func:`garden_proposal_lock`. Returns ``False`` and writes nothing when
        `proposal_id` already carries a closure — insert-if-absent."""
        ...


def compose_minted_body(body: str, findings: Sequence[Finding]) -> str:
    """Wrap ``body`` with a "Related findings" section — one snapshot bullet per
    ``findings`` entry plus the two lease-scoped read verbs. Empty
    ``findings`` returns ``body`` unchanged — no section, no preamble."""
    if not findings:
        return body
    bullets = "\n".join(f"- `{f.finding_id}` — {f.class_} — {f.locus} — {f.state}" for f in findings)
    return (
        f"{body}\n\n"
        "## Related findings\n\n"
        "These are the findings this work item answers, with each one's state as of this "
        "accept — read them for their current state with `winter runner finding list`, or "
        "one in full with `winter runner finding get <finding-id>`.\n\n"
        f"{bullets}"
    )


#: The key the closure takes its default graph under: ensures the tenant's default graph exists and returns it, supplied
#: by the API edge's wiring, which holds the packaged graph this area cannot import.
DefaultGraphEnsurer = Callable[[], Graph]


class GardenProposalClosureService:
    """Close a garden proposal — pass or accept — over the closure write seam,
    :class:`~winter_fleet.hub.domain.work_items.editing.WorkItemEditService` (an accept's mint-with-link path),
    and `default_graph`. Every refusal is :class:`GardenProposalClosure`'s own; this service declares the
    proposal's :func:`garden_proposal_lock`, re-reads its closure under it, reads the clock, decides, and
    writes in that one unit, turning a closure the insert finds into :class:`GardenProposalAlreadyClosed`."""

    def __init__(
        self,
        *,
        closures: IWriteGardenProposalClosureRepository,
        items: WorkItemEditService,
        default_graph: DefaultGraphEnsurer,
        clock: IClock,
        transactions: IHubTransactions,
    ) -> None:
        self._transactions = transactions
        self._closures = closures
        self._items = items
        self._default_graph = default_graph
        self._clock = clock

    @property
    def items(self) -> WorkItemEditService:
        return self._items

    def pass_(self, proposal: GardenProposal, *, reason: str, by: str) -> GardenProposalClosure:
        """Pass ``proposal`` (:meth:`GardenProposalClosure.passing`)."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[garden_proposal_lock(proposal.proposal_id)])
            closure = GardenProposalClosure.passing(
                proposal,
                self._closures.get(proposal.proposal_id, transaction=locked),
                reason=reason,
                by=by,
                at=self._clock.now(),
            )
            assert closure.reason is not None
            if not self._closures.record_pass(
                proposal.proposal_id, reason=closure.reason, closed_by=by, at=closure.closed_at, transaction=locked
            ):
                self._raise_already_closed(proposal.proposal_id, locked)
        return closure

    def accept(
        self,
        proposal: GardenProposal,
        *,
        reason: str | None,
        by: str,
        body: str | None,
        mint: bool,
        findings: Sequence[Finding],
        urgency: StatedUrgency | None = None,
    ) -> AcceptedGardenProposal:
        """Accept ``proposal`` — ``blizzard-context:/domain/findings-and-proposals.md`` §Closing a proposal.
        A closed proposal is refused first (:class:`GardenProposalAlreadyClosed`), whatever else the accept states.
        ``mint=True`` then requires the stated ``urgency``, as the edge resolved it, live, and resolves the default
        graph; its chunk carries that urgency or the tenant's default. Raises
        :class:`GardenProposalMintFieldWithoutMint` for a body or urgency on a non-minting accept,
        :class:`~winter_fleet.hub.domain.urgency.model.UrgencyUnknown` or
        :class:`~winter_fleet.hub.domain.urgency.model.UrgencyRetired` for a minting accept's urgency, and
        :class:`~winter_fleet.hub.domain.chunk.ingest.IngestConflict` on a raced ref."""
        if not mint:
            return self._accept_declining(proposal, reason=reason, by=by, body=body, urgency=urgency)
        # The early refusal: a closed proposal is refused before the default graph is resolved or a ref allocated.
        # The decision is the locked re-read below.
        early = MintingAccept.of(
            proposal, self._closures.get(proposal.proposal_id), reason=reason, body=body, findings=findings
        )
        stated = None if urgency is None else require_live(URGENCY_FIELD, urgency.key, urgency.urgency)
        drafted = self._items.draft_mint(
            RESERVED_HUB_SOURCE_NAME,
            title=early.title,
            body=early.body,
            graph=self._default_graph(),
            project_id=ProjectId(proposal.project_id),
            urgency=stated,
        )
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[*drafted.lock_keys(), garden_proposal_lock(proposal.proposal_id)])
            accept = MintingAccept.of(
                proposal,
                self._closures.get(proposal.proposal_id, transaction=locked),
                reason=reason,
                body=body,
                findings=findings,
            )
            if not self._closures.record_accept_mint(
                proposal.proposal_id,
                pointer=drafted.pointer,
                reason=accept.reason,
                closed_by=by,
                at=drafted.at,
                transaction=locked,
            ):
                self._raise_already_closed(proposal.proposal_id, locked)
            minted = self._items.mint_drafted(
                drafted, author=WorkItemAuthor.user(by), stated_priority=None, transaction=locked
            )
        return AcceptedGardenProposal(
            closure=GardenProposalClosure.accepted_minting(accept, minted.item, by=by), chunk_id=minted.chunk_id
        )

    def _accept_declining(
        self,
        proposal: GardenProposal,
        *,
        reason: str | None,
        by: str,
        body: str | None,
        urgency: StatedUrgency | None,
    ) -> AcceptedGardenProposal:
        """Accept ``proposal`` minting no item (:meth:`GardenProposalClosure.accepted_declining`)."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[garden_proposal_lock(proposal.proposal_id)])
            closure = GardenProposalClosure.accepted_declining(
                proposal,
                self._closures.get(proposal.proposal_id, transaction=locked),
                reason=reason,
                body=body,
                by=by,
                at=self._clock.now(),
                urgency=urgency,
            )
            if not self._closures.record_accept_decline(
                proposal.proposal_id, reason=closure.reason, closed_by=by, at=closure.closed_at, transaction=locked
            ):
                self._raise_already_closed(proposal.proposal_id, locked)
        return AcceptedGardenProposal(closure=closure, chunk_id=None)

    def _raise_already_closed(self, proposal_id: str, transaction: Transaction | None) -> NoReturn:
        closure = self._closures.get(proposal_id, transaction=transaction)
        assert closure is not None
        raise GardenProposalAlreadyClosed(proposal_id, closure)
