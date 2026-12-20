"""Garden-proposal domain model —
`blizzard-context:/domain/findings-and-proposals.md` §A proposal's origin: a routine's
run, or an operator owns what a proposal is, and §A proposal's findings are optional
whether it needs a finding. Named `garden_proposals`/`GardenProposal` throughout —
never the bare `proposal`/`Proposal` a work-item proposal already claims."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.garden_proposals import (
    GardenProposalClosureKind,
    GardenProposalItemOutcome,
    GardenProposalOrigin,
)
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.garden.findings.model import Finding
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType

if TYPE_CHECKING:
    # Deferred to break the cycle: `src/winter_fleet/hub/domain/garden/proposals/closure.py` itself imports
    # `GardenProposal` and `GardenProposalAlreadyClosed` from this module.
    from winter_fleet.hub.domain.garden.proposals.closure import (
        GardenProposalClosure,
        IReadGardenProposalClosureRepository,
    )
    from winter_fleet.hub.domain.garden.routines import Routine
    from winter_fleet.hub.domain.projects.model import Project


def garden_proposal_lock(proposal_id: str) -> LockKey:
    """The keyed lock on the garden proposal ``proposal_id`` (``bzh:transaction-graduation``): every unit editing,
    linking, unlinking, or closing the proposal declares it, and decides on its closure re-read under it."""
    return LockKey(LockNamespace.GARDEN_PROPOSAL, proposal_id)


class DuplicateProposalFindingError(ValueError):
    """The same finding named more than once in one proposal's `findings`, or in one
    `attach`/`detach` call."""

    def __init__(self, finding_id: str) -> None:
        super().__init__(f"finding {finding_id!r} named more than once")


class GardenProposalFindingExitedError(ValueError):
    """`create`/`attach` named an exited finding — the whole
    call is refused, nothing links."""

    def __init__(self, finding_id: str) -> None:
        super().__init__(f"finding {finding_id!r} has been exited")
        self.finding_id = finding_id


class GardenProposalFindingOtherProjectError(ValueError):
    """`create`/`attach` named a finding of a project other than the proposal's — the whole
    call is refused, nothing links."""

    def __init__(self, finding_id: str) -> None:
        super().__init__(f"finding {finding_id!r} belongs to another project than the proposal")
        self.finding_id = finding_id


class GardenProposalRoutineOtherProjectError(ValueError):
    """`create_operator` named a routine of a project other than the proposal's — the whole
    call is refused."""

    def __init__(self, routine_name: str) -> None:
        super().__init__(f"routine {routine_name!r} belongs to another project than the proposal")
        self.routine_name = routine_name


class GardenProposalFindingAlreadyLinkedError(ValueError):
    """`attach` named a finding already linked to *this* proposal —
    re-linking a finding already linked to *another* proposal, open or closed, is
    allowed."""

    def __init__(self, proposal_id: str, finding_id: str) -> None:
        super().__init__(f"finding {finding_id!r} is already linked to proposal {proposal_id}")
        self.proposal_id = proposal_id
        self.finding_id = finding_id


class GardenProposalFindingNotLinkedError(ValueError):
    """`detach` named a finding not linked to this proposal."""

    def __init__(self, proposal_id: str, finding_id: str) -> None:
        super().__init__(f"finding {finding_id!r} is not linked to proposal {proposal_id}")
        self.proposal_id = proposal_id
        self.finding_id = finding_id


class GardenProposalBlankFieldError(ValueError):
    """`create_operator`/`edit` named a blank title, class, or body —
    the whole call is refused."""

    def __init__(self, field_name: str) -> None:
        super().__init__(f"{field_name} must not be blank")
        self.field_name = field_name


class GardenProposalEmptyEditError(ValueError):
    """An `edit` named no field — every one of `GardenProposalEdit`'s fields left
    `UNSET`."""

    def __init__(self, proposal_id: str) -> None:
        super().__init__(f"edit of garden proposal {proposal_id} must supply at least one field")
        self.proposal_id = proposal_id


class GardenProposalNoFindingsError(ValueError):
    """An `attach`/`detach` named no finding — the same refusal an edit naming no field
    meets."""

    def __init__(self, proposal_id: str) -> None:
        super().__init__(f"attach or detach on garden proposal {proposal_id} must name at least one finding")
        self.proposal_id = proposal_id


class GardenProposalAlreadyClosed(Exception):
    """A pass, accept, edit, attach, or detach targeted a proposal that already carries a
    closure — closure is terminal, so no verb is retroactive."""

    def __init__(self, proposal_id: str, closure: GardenProposalClosure) -> None:
        super().__init__(f"garden proposal {proposal_id} is already {closure.closure.value}")
        self.proposal_id = proposal_id
        self.closure = closure


class RoutineProposalState(StrEnum):
    """Select open, closed, or all of a routine's garden proposals."""

    OPEN = "open"
    CLOSED = "closed"
    ALL = "all"


class GardenProposalState(StrEnum):
    """A garden proposal's state, derived from its closure row (:func:`garden_proposal_state`)
    and never stored: open until a pass or an accept closes it, and every closed state
    terminal."""

    OPEN = "open"
    PASSED = "passed"
    ACCEPTED_MINTED = "accepted_minted"
    ACCEPTED_DECLINED = "accepted_declined"


class GardenProposalVerb(StrEnum):
    """The verbs that reach an existing garden proposal. ``DELIVER`` is the item an
    accepted, minting closure minted being delivered, which closes the proposal's
    still-live findings."""

    EDIT = "edit"
    ATTACH = "attach"
    DETACH = "detach"
    PASS = "pass"
    ACCEPT = "accept"
    DELIVER = "deliver"


#: Which verbs are legal from which state (``blizzard-context:/domain/findings-and-proposals.md``).
GARDEN_PROPOSAL_TRANSITIONS: Mapping[GardenProposalState, frozenset[GardenProposalVerb]] = {
    GardenProposalState.OPEN: frozenset(
        {
            GardenProposalVerb.EDIT,
            GardenProposalVerb.ATTACH,
            GardenProposalVerb.DETACH,
            GardenProposalVerb.PASS,
            GardenProposalVerb.ACCEPT,
        }
    ),
    GardenProposalState.PASSED: frozenset(),
    GardenProposalState.ACCEPTED_MINTED: frozenset({GardenProposalVerb.DELIVER}),
    GardenProposalState.ACCEPTED_DECLINED: frozenset(),
}


def garden_proposal_state(
    closure: GardenProposalClosureKind | None, item_outcome: GardenProposalItemOutcome | None
) -> GardenProposalState:
    """The state a closure row's kind and item outcome put its proposal in; no closure is
    `OPEN`. An `ACCEPTED` closure carrying no item outcome is refused rather than guessed."""
    if closure is None:
        return GardenProposalState.OPEN
    if closure is GardenProposalClosureKind.PASSED:
        return GardenProposalState.PASSED
    if item_outcome is GardenProposalItemOutcome.MINTED:
        return GardenProposalState.ACCEPTED_MINTED
    if item_outcome is GardenProposalItemOutcome.DECLINED:
        return GardenProposalState.ACCEPTED_DECLINED
    raise ValueError(f"accepted closure carries no item_outcome: {closure!r}")


def verb_legal_from(state: GardenProposalState, verb: GardenProposalVerb) -> bool:
    """Whether :data:`GARDEN_PROPOSAL_TRANSITIONS` allows `verb` from `state`."""
    return verb in GARDEN_PROPOSAL_TRANSITIONS[state]


def require_text(value: str, field_name: str) -> str:
    """`value` stripped; :class:`GardenProposalBlankFieldError` naming `field_name` when
    nothing is left. A proposal's title, class, and body are never blank, whichever door
    wrote them."""
    text = value.strip()
    if not text:
        raise GardenProposalBlankFieldError(field_name)
    return text


def citable_finding_ids(findings: Sequence[Finding], *, require_unexited: bool) -> list[str]:
    """The ids of `findings`, in order, refusing per finding a repeat
    (:class:`DuplicateProposalFindingError`) and then, when `require_unexited`, an exited
    one (:class:`GardenProposalFindingExitedError`). `delivered` and `gone` findings are
    citable — only an exit bars one."""
    finding_ids: list[str] = []
    seen: set[str] = set()
    for finding in findings:
        if finding.finding_id in seen:
            raise DuplicateProposalFindingError(finding.finding_id)
        seen.add(finding.finding_id)
        if require_unexited and finding.exited:
            raise GardenProposalFindingExitedError(finding.finding_id)
        finding_ids.append(finding.finding_id)
    return finding_ids


def require_own_project(findings: Sequence[Finding], project_id: str) -> None:
    """Refuse, naming the first, a finding of a project other than `project_id`
    (:class:`GardenProposalFindingOtherProjectError`) — a proposal cites only its own project's findings."""
    for finding in findings:
        if finding.project_id != project_id:
            raise GardenProposalFindingOtherProjectError(finding.finding_id)


@domain_model
@dataclass(frozen=True)
class GardenProposal:
    proposal_id: str
    origin: GardenProposalOrigin
    routine_name: str | None
    class_: str
    title: str
    body: str
    created_at: datetime
    created_by: str | None = None  # set only for `GardenProposalOrigin.OPERATOR`
    findings: list[str] = field(default_factory=list[str])  # the finding ids this proposal answers
    project_id: str = field(kw_only=True)  # a routine-run's routine's project, or the operator's call's

    @classmethod
    def operator(
        cls,
        proposal_id: str,
        *,
        project_id: str,
        created_by: str,
        routine: Routine | None,
        class_: str,
        title: str,
        body: str,
        findings: Sequence[Finding],
        at: datetime,
    ) -> GardenProposal:
        """An operator-authored proposal, its text stored stripped. Refuses a blank title,
        then class, then body, then a repeated or exited finding, then one of another
        project than `project_id`, then a `routine` of another project than `project_id` — the whole
        proposal, nothing linked. `routine` is the one the caller resolved, or none."""
        title = require_text(title, "title")
        class_ = require_text(class_, "class")
        body = require_text(body, "body")
        finding_ids = citable_finding_ids(findings, require_unexited=True)
        require_own_project(findings, project_id)
        if routine is not None and routine.project_id != project_id:
            raise GardenProposalRoutineOtherProjectError(routine.slug)
        return cls(
            proposal_id=proposal_id,
            origin=GardenProposalOrigin.OPERATOR,
            routine_name=routine.slug if routine is not None else None,
            class_=class_,
            title=title,
            body=body,
            created_at=at,
            created_by=created_by,
            findings=finding_ids,
            project_id=project_id,
        )

    def require_legal(self, verb: GardenProposalVerb, closure: GardenProposalClosure | None) -> None:
        """Refuse `verb` with :class:`GardenProposalAlreadyClosed` when
        :data:`GARDEN_PROPOSAL_TRANSITIONS` does not allow it from the state `closure`
        puts this proposal in."""
        state = closure.state if closure is not None else GardenProposalState.OPEN
        if not verb_legal_from(state, verb):
            assert closure is not None  # every verb but DELIVER is legal while open
            raise GardenProposalAlreadyClosed(self.proposal_id, closure)

    def edit_fields(self, edit: GardenProposalEdit, *, closure: GardenProposalClosure | None) -> GardenProposalEdit:
        """`edit` with every given field stripped. Refuses a closed proposal first, then an
        edit naming no field, then a blank given field."""
        self.require_legal(GardenProposalVerb.EDIT, closure)
        return edit.normalized(self.proposal_id)

    def attachable(self, findings: Sequence[Finding], *, closure: GardenProposalClosure | None) -> list[str]:
        """The ids to link. Refuses a closed proposal first, then an empty list, then per
        finding a repeat or an exited one, then one of another project than this proposal's,
        then one already linked to this proposal — linked to another proposal, open or
        closed, is allowed."""
        self.require_legal(GardenProposalVerb.ATTACH, closure)
        if not findings:
            raise GardenProposalNoFindingsError(self.proposal_id)
        finding_ids = citable_finding_ids(findings, require_unexited=True)
        require_own_project(findings, self.project_id)
        for finding_id in finding_ids:
            if finding_id in self.findings:
                raise GardenProposalFindingAlreadyLinkedError(self.proposal_id, finding_id)
        return finding_ids

    def detachable(self, findings: Sequence[Finding], *, closure: GardenProposalClosure | None) -> list[str]:
        """The ids to unlink. Refuses a closed proposal first, then an empty list, then a
        repeat, then one not linked to this proposal; an exited finding detaches."""
        self.require_legal(GardenProposalVerb.DETACH, closure)
        if not findings:
            raise GardenProposalNoFindingsError(self.proposal_id)
        finding_ids = citable_finding_ids(findings, require_unexited=False)
        for finding_id in finding_ids:
            if finding_id not in self.findings:
                raise GardenProposalFindingNotLinkedError(self.proposal_id, finding_id)
        return finding_ids


def pair_with_closures(
    proposals: Sequence[GardenProposal],
    closures: Mapping[str, GardenProposalClosure],
    state: RoutineProposalState,
) -> list[tuple[GardenProposal, GardenProposalClosure | None]]:
    """Each of `proposals` paired with its closure from `closures`, in order: `OPEN` pairs
    every one with none, `CLOSED` keeps only those carrying a closure, `ALL` keeps every
    one."""
    if state is RoutineProposalState.OPEN:
        return [(p, None) for p in proposals]
    if state is RoutineProposalState.CLOSED:
        return [(p, closures[p.proposal_id]) for p in proposals if p.proposal_id in closures]
    return [(p, closures.get(p.proposal_id)) for p in proposals]


# --- Repository seams (I-prefix, read/write split — bzh:repository-split) ----


@domain_model
@dataclass(frozen=True)
class GardenProposalCounts:
    """One project's origin/routine/class triple's garden-proposal counts over a window:
    `open`, `passed`, `accepted_with_item`,
    `accepted_without_item` — each a closure-state bucket. `created` is always their
    sum, derived rather than stored, so it can never disagree with the four it sums."""

    project_id: str
    origin: GardenProposalOrigin
    routine_name: str | None
    class_: str
    open: int
    passed: int
    accepted_with_item: int
    accepted_without_item: int

    @property
    def created(self) -> int:
        return self.open + self.passed + self.accepted_with_item + self.accepted_without_item


@domain_model
@dataclass(frozen=True)
class GardenProposalPage:
    """A bounded, keyset-paginated page of :meth:`IReadGardenProposalRepository.list_page`
    — ``next_cursor`` is ``None`` on the last one."""

    proposals: list[GardenProposal]
    next_cursor: str | None


class IReadGardenProposalRepository(Protocol):
    """Read-only garden-proposal access."""

    def get(self, proposal_id: str, *, transaction: Transaction | None = None) -> GardenProposal | None:
        """`proposal_id`'s proposal, findings included, or `None` when none — read in `transaction` when one is
        given (``bzh:transaction-participation``)."""
        ...

    def get_many(self, proposal_ids: Sequence[str]) -> dict[str, GardenProposal]:
        """`get`'s batched sibling (`bzh:bulk-reconstitution`) — every proposal among
        `proposal_ids`, findings included, keyed by `proposal_id`; an id that doesn't
        resolve is simply absent."""
        ...

    def list_all(self) -> list[GardenProposal]: ...

    def list_page(
        self,
        *,
        cursor: str | None = None,
        limit: int,
        origin: GardenProposalOrigin | None = None,
        project_id: str | None = None,
        routine_name: str | None = None,
        state: RoutineProposalState | None = None,
    ) -> GardenProposalPage:
        """`list_all`'s bounded sibling, ordered ``(created_at desc, proposal_id desc)``.
        ``routine_name`` narrows to one routine and ``state`` to one closure state (``None`` and
        ``ALL`` read every one) — together `list_for_routine`'s keyset-paged form.
        ``cursor`` is a prior :attr:`GardenProposalPage.next_cursor`;
        any other raises :class:`~winter_fleet.hub.domain.kernel.pagination.MalformedCursor`.
        ``origin`` narrows to one origin and ``project_id`` to one project when given, each applied in SQL inside
        the keyset window."""
        ...

    def list_for_routine(
        self, project_id: str, routine_name: str, *, state: RoutineProposalState = RoutineProposalState.ALL
    ) -> list[GardenProposal]:
        """Every proposal `routine_name` has raised, newest first — `list_all`'s
        routine-narrowed sibling, across every scope. Includes an `operator`-origin proposal that names
        `routine_name`. ``OPEN``/``CLOSED`` select closure state before hydrating
        proposal bodies and linked findings; ``ALL`` reads the full history."""
        ...

    def counts_by_class(
        self,
        *,
        since: datetime,
        until: datetime,
        routine_name: str | None = None,
        project_id: str | None = None,
        origin: GardenProposalOrigin | None = None,
    ) -> list[GardenProposalCounts]:
        """Garden-proposal counts grouped by `(project_id, origin, routine_name,
        class_)`, over `[since, until)` on `created_at` — current closure state, not
        closure time. `project_id` narrows to one project's rows. `routine_name` narrows to one routine's rows of
        both origins when given, else every routine; `origin` narrows to one origin,
        applied in SQL. Rows ordered `(origin, routine_name, class_, project_id)`."""
        ...


class IWriteGardenProposalRepository(IReadGardenProposalRepository, Protocol):
    """Adds the garden-proposal writes."""

    def create(
        self,
        proposal_id: str,
        *,
        origin: GardenProposalOrigin,
        project_id: str,
        routine_name: str | None,
        created_by: str | None = None,
        class_: str,
        title: str,
        body: str,
        findings: list[str],
        at: datetime,
    ) -> GardenProposal:
        """Insert the proposal row and its `garden_proposal_findings` link rows, in one
        transaction. Raises :class:`GardenProposalFindingOtherProjectError`, writing nothing,
        when a finding belongs to a project other than `project_id`. `findings` may be empty."""
        ...

    def edit(self, proposal_id: str, edit: GardenProposalEdit, *, transaction: LockedTransaction) -> GardenProposal:
        """Write only the fields `edit` gives, in place (no edit-history table), leaving
        every `UNSET` column as it stands, in `transaction`, which holds
        :func:`garden_proposal_lock` — the caller has already refused a closed proposal under it.
        `edit`'s given fields arrive already stripped and validated."""
        ...

    def attach(self, proposal_id: str, finding_ids: Sequence[str], *, transaction: LockedTransaction) -> GardenProposal:
        """Link `finding_ids` to `proposal_id` in `transaction`, which holds :func:`garden_proposal_lock`.
        Raises :class:`GardenProposalFindingAlreadyLinkedError` when a finding is already linked, re-read in
        that unit, and :class:`GardenProposalFindingOtherProjectError` when one belongs to a project other than
        the proposal's. `finding_ids` may be empty."""
        ...

    def detach(self, proposal_id: str, finding_ids: Sequence[str], *, transaction: LockedTransaction) -> GardenProposal:
        """Unlink `finding_ids` from `proposal_id` in `transaction`, which holds
        :func:`garden_proposal_lock`. `finding_ids` may be empty."""
        ...

    def insert_delivered(self, proposals: Sequence[DeliveredProposal], *, transaction: LockedTransaction) -> None:
        """Insert every routine-run proposal row a garden delivery mints, in ``transaction``, with no link row."""
        ...

    def link_findings(self, links: Sequence[tuple[str, str]], *, transaction: LockedTransaction) -> None:
        """Insert every ``(proposal_id, finding_id)`` link row in ``transaction``; the caller has already refused a
        finding of another project."""
        ...


@domain_model
@dataclass(frozen=True)
class DeliveredProposal:
    """One fully-formed routine-run ``garden_proposals`` row a garden delivery mints, keyed for idempotence on
    ``(source_artifact_id, ref)``."""

    proposal_id: str
    project_id: str
    routine_name: str
    class_: str
    title: str
    body: str
    source_artifact_id: str
    ref: str
    created_at: datetime


@domain_model
@dataclass(frozen=True)
class GardenProposalEdit:
    """The fields a single all-or-nothing garden-proposal edit request supplies,
    the same sentinel shape
    :class:`~winter_fleet.hub.domain.work_items.editing.WorkItemEdit` carries: a field absent from
    `edit` is left unchanged, distinct from an explicit clear (title/class_/body never
    accept `None` — they are never cleared, only replaced)."""

    title: str | UnsetType = field(default=UNSET)
    class_: str | UnsetType = field(default=UNSET)
    body: str | UnsetType = field(default=UNSET)

    def normalized(self, proposal_id: str) -> GardenProposalEdit:
        """This edit with every given field stripped. Refuses an edit naming no field
        (:class:`GardenProposalEmptyEditError`), then a blank given field, title before
        class before body (:class:`GardenProposalBlankFieldError`)."""
        if self.title is UNSET and self.class_ is UNSET and self.body is UNSET:
            raise GardenProposalEmptyEditError(proposal_id)
        return GardenProposalEdit(
            title=self.title if self.title is UNSET else require_text(self.title, "title"),
            class_=self.class_ if self.class_ is UNSET else require_text(self.class_, "class"),
            body=self.body if self.body is UNSET else require_text(self.body, "body"),
        )


class GardenProposalAuthoring:
    """The operator-facing verbs — `create_operator`, `edit`, `attach`, `detach` — over already-loaded
    objects. Every refusal is :class:`GardenProposal`'s own; this service mints the id and instant, and for
    each change declares the proposal's :func:`garden_proposal_lock`, re-reads its closure under it, decides,
    and writes in that one unit."""

    def __init__(
        self,
        *,
        proposals: IWriteGardenProposalRepository,
        closures: IReadGardenProposalClosureRepository,
        clock: IClock,
        transactions: IHubTransactions,
    ) -> None:
        self._proposals = proposals
        self._closures = closures
        self._clock = clock
        self._transactions = transactions

    @property
    def proposals(self) -> IWriteGardenProposalRepository:
        return self._proposals

    @property
    def closures(self) -> IReadGardenProposalClosureRepository:
        return self._closures

    def create_operator(
        self,
        *,
        project: Project,
        created_by: str,
        routine: Routine | None,
        class_: str,
        title: str,
        body: str,
        findings: Sequence[Finding],
    ) -> GardenProposal:
        """Mint an operator-authored proposal (:meth:`GardenProposal.operator`) in `project`, naming
        `routine.slug` when the caller resolved one, else none. `routine` must belong to `project`."""
        at = self._clock.now()
        draft = GardenProposal.operator(
            Id.mint_at(IdPrefix.GARDEN_PROPOSAL, at).value,
            project_id=project.project_id,
            created_by=created_by,
            routine=routine,
            class_=class_,
            title=title,
            body=body,
            findings=findings,
            at=at,
        )
        return self._proposals.create(
            draft.proposal_id,
            origin=draft.origin,
            project_id=draft.project_id,
            routine_name=draft.routine_name,
            created_by=draft.created_by,
            class_=draft.class_,
            title=draft.title,
            body=draft.body,
            findings=draft.findings,
            at=draft.created_at,
        )

    def edit(self, proposal: GardenProposal, edit: GardenProposalEdit) -> GardenProposal:
        """Apply only `edit`'s given fields (:meth:`GardenProposal.edit_fields`), so a
        field it leaves out keeps a concurrent edit's value."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[garden_proposal_lock(proposal.proposal_id)])
            closure = self._closures.get(proposal.proposal_id, transaction=locked)
            fields = proposal.edit_fields(edit, closure=closure)
            return self._proposals.edit(proposal.proposal_id, fields, transaction=locked)

    def attach(self, proposal: GardenProposal, findings: Sequence[Finding]) -> GardenProposal:
        """Link `findings` to `proposal` (:meth:`GardenProposal.attachable`), judged against its links re-read
        under its lock, not the copy handed in."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[garden_proposal_lock(proposal.proposal_id)])
            current = self._proposals.get(proposal.proposal_id, transaction=locked)
            assert current is not None
            closure = self._closures.get(proposal.proposal_id, transaction=locked)
            finding_ids = current.attachable(findings, closure=closure)
            return self._proposals.attach(proposal.proposal_id, finding_ids, transaction=locked)

    def detach(self, proposal: GardenProposal, findings: Sequence[Finding]) -> GardenProposal:
        """Unlink `findings` from `proposal` (:meth:`GardenProposal.detachable`), judged against its links re-read
        under its lock, not the copy handed in."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[garden_proposal_lock(proposal.proposal_id)])
            current = self._proposals.get(proposal.proposal_id, transaction=locked)
            assert current is not None
            closure = self._closures.get(proposal.proposal_id, transaction=locked)
            finding_ids = current.detachable(findings, closure=closure)
            return self._proposals.detach(proposal.proposal_id, finding_ids, transaction=locked)


class RoutineGardenProposalReader:
    """A routine's garden proposals, filtered by `RoutineProposalState` and paired with
    each one's closure — `list_for_routine`'s own composed reader. Open means still
    awaiting a person's pass or accept."""

    def __init__(
        self, *, proposals: IReadGardenProposalRepository, closures: IReadGardenProposalClosureRepository
    ) -> None:
        self._proposals = proposals
        self._closures = closures

    def list_for_routine(
        self, project_id: str, routine_name: str, state: RoutineProposalState = RoutineProposalState.OPEN
    ) -> list[tuple[GardenProposal, GardenProposalClosure | None]]:
        proposals = self._proposals.list_for_routine(project_id, routine_name, state=state)
        if state is RoutineProposalState.OPEN:
            return pair_with_closures(proposals, {}, state)
        return pair_with_closures(proposals, self._closures.get_many([p.proposal_id for p in proposals]), state)

    def list_page_for_routine(
        self,
        project_id: str,
        routine_name: str,
        *,
        state: RoutineProposalState,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[tuple[GardenProposal, GardenProposalClosure | None]], str | None]:
        """`list_for_routine`'s keyset-paged form: one page of the same newest-first docket, paired
        with closures, and the cursor of the next page (`None` on the last). Raises
        :class:`~winter_fleet.hub.domain.kernel.pagination.MalformedCursor` on a cursor it did not issue."""
        page = self._proposals.list_page(
            cursor=cursor, limit=limit, project_id=project_id, routine_name=routine_name, state=state
        )
        closures = (
            {}
            if state is RoutineProposalState.OPEN
            else self._closures.get_many([p.proposal_id for p in page.proposals])
        )
        return pair_with_closures(page.proposals, closures, state), page.next_cursor
