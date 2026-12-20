"""The landing seam: the roles the hub acts on one repository's forge through, and the values that cross them.

An adapter is built for one repository — its forge's addresses, its ``owner/repo``, and its revealed credential — so no
operation names a forge, an owner, or a token. The roles stay apart (``bzh:seam-size-ceiling``): a caller is typed
against the ones it calls. This module imports no HTTP client, so an action may name it (``bzh:hub-action-purity``)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.repositories import RepositoryId
from winter_fleet.hub.domain.kernel.forge_refusals import AuthRefusal, ClassifiedRefusal, ForgeDiagnostic


class ComparisonStatus(StrEnum):
    IDENTICAL = "identical"
    AHEAD = "ahead"
    BEHIND = "behind"
    DIVERGED = "diverged"


class ChangeListing(StrEnum):
    """Which changes :meth:`IForgeChanges.changes` lists; ``closed`` includes merged."""

    OPEN = "open"
    CLOSED = "closed"


class ChangeState(StrEnum):
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


class Mergeability(StrEnum):
    """``pending`` while the forge has not decided, or answers a state the hub does not merge through."""

    MERGEABLE = "mergeable"
    BEHIND = "behind"
    CONFLICTING = "conflicting"
    BLOCKED = "blocked"
    DRAFT = "draft"
    PENDING = "pending"


class UpdateOutcome(StrEnum):
    """``conflict`` when the forge could not bring the change up to its base without a person; ``refused`` for any
    other refusal."""

    ACCEPTED = "accepted"
    CONFLICT = "conflict"
    REFUSED = "refused"


class RerunOutcome(StrEnum):
    """``run-in-progress`` when the forge refused because the run is still going; ``refused`` for any other refusal
    (permissions, not an Actions job, a stale attempt)."""

    ACCEPTED = "accepted"
    RUN_IN_PROGRESS = "run-in-progress"
    REFUSED = "refused"


class UpdateMethod(StrEnum):
    MERGE = "merge"
    REBASE = "rebase"


class MergeMethod(StrEnum):
    MERGE = "merge"
    SQUASH = "squash"
    REBASE = "rebase"


@domain_model
@dataclass(frozen=True)
class LandingOptions:
    """Repository-allowed landing methods in forge preference order, and the native update method."""

    methods: tuple[MergeMethod, ...]
    update_method: UpdateMethod

    def intended(self) -> MergeMethod | None:
        """The method the hub lands by: the first allowed one, in forge preference order."""
        return self.methods[0] if self.methods else None

    def cannot_land(self, change: Change) -> bool:
        """True when the intended method cannot land ``change``'s head: a rebase landing of a head the forge reads as
        not rebaseable. An unknown ``rebaseable`` never counts, and no other allowed method stands in for the
        intended one."""
        return self.intended() is MergeMethod.REBASE and change.rebaseable is False

    def describe(self) -> str:
        return ", ".join(str(method) for method in self.methods) or "none"


@domain_model
@dataclass(frozen=True)
class MethodRefusal:
    method: MergeMethod
    reason: str
    diagnostic: ForgeDiagnostic | None = None


@domain_model
@dataclass(frozen=True)
class MethodExhaustion:
    allowed: tuple[MergeMethod, ...]
    refusals: tuple[MethodRefusal, ...]


class CheckOutcome(StrEnum):
    """The only part of a check ever routed on; ``neutral`` counts as green wherever ``passed`` does."""

    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"
    NEUTRAL = "neutral"


class CheckSource(StrEnum):
    CHECK_RUN = "check-run"
    STATUS = "status"


class BranchRule(StrEnum):
    """A branch rule a forge names when it refuses a change; ``other`` is one the seam has no word for."""

    LINEAR_HISTORY = "linear-history"
    SIGNATURES = "signatures"
    REVIEW = "review"
    REQUIRED_CHECK = "required-check"
    OTHER = "other"


@domain_model
@dataclass(frozen=True)
class BranchRules:
    """What the forge says governs changes landing on one branch, read only to explain a refusal. Each field is
    ``None`` when the forge's answer did not settle it: ``linear_history``, ``signatures`` and ``review`` are ``True``
    when a rule requires them, and ``required_checks`` names every check a rule requires to pass."""

    linear_history: bool | None = None
    signatures: bool | None = None
    review: bool | None = None
    required_checks: tuple[str, ...] | None = None


class ForgeObject(StrEnum):
    """What a :class:`ForgeNotFound` says does not exist."""

    REPOSITORY = "repository"
    BRANCH = "branch"
    CHANGE = "change"
    CHECK = "check"
    REVISION = "revision"


@domain_model
@dataclass(frozen=True)
class CommitSummary:
    revision: str
    parents: tuple[str, ...]


@domain_model
@dataclass(frozen=True)
class FileChange:
    """One file a comparison changed; ``patch`` is ``None`` when the forge gave none."""

    path: str
    previous_path: str | None
    status: str
    blob: str | None
    patch: str | None
    additions: int
    deletions: int


@domain_model
@dataclass(frozen=True)
class Comparison:
    """``base...head``: ``commits`` are the head side's, ``commits_truncated`` says there are fewer of them than the
    head is ``ahead``, and ``files_truncated`` says the forge cut the file list short."""

    status: ComparisonStatus
    ahead: int
    behind: int
    merge_base: str | None
    commits: tuple[CommitSummary, ...]
    commits_truncated: bool
    files: tuple[FileChange, ...]
    files_truncated: bool


@domain_model
@dataclass(frozen=True)
class CommitPresence:
    exists: bool
    authored_at: datetime | None = None


@domain_model
@dataclass(frozen=True)
class CommitEvidence:
    revision: str
    tree: str
    parents: tuple[str, ...]
    author_name: str
    author_email: str
    author_date: str
    message: str


@domain_model
@dataclass(frozen=True)
class TreeEntry:
    path: str
    mode: str
    kind: str
    revision: str


@domain_model
@dataclass(frozen=True)
class Change:
    """A pull or merge request. ``base_revision`` is the base revision the forge last compared it against;
    ``merged_revision``, set once ``state`` is merged, is the commit the merge put on the base — never the head."""

    number: int
    head: str
    head_revision: str
    base: str
    base_revision: str
    state: ChangeState
    mergeability: Mergeability
    web_url: str
    merged_revision: str | None
    closed_at: datetime | None = None
    #: Whether the forge can replay the head onto the base as a rebase landing; ``None`` when it has not said.
    rebaseable: bool | None = None


@domain_model
@dataclass(frozen=True)
class Update:
    """The forge's answer to one update request. ``detail`` is the forge's own status and message, sanitized and
    carried for display only; empty when it accepted."""

    outcome: UpdateOutcome
    method: UpdateMethod
    detail: str = ""


@domain_model
@dataclass(frozen=True)
class Rerun:
    """The forge's answer to one re-run request. ``detail`` is the forge's own status and message, carried for
    display only."""

    outcome: RerunOutcome
    detail: str = ""


@domain_model
@dataclass(frozen=True)
class Check:
    """One check on a revision. ``detail`` is the forge's own word for the result and ``details_url`` the page of its
    log, both carried for display only."""

    id: str
    name: str
    outcome: CheckOutcome
    detail: str
    details_url: str | None
    source: CheckSource = CheckSource.CHECK_RUN


class ForgeError(Exception):
    """A forge call's answer the hub cannot take as a value."""


class ForgeNotFound(ForgeError):
    """Something the call named does not exist, or this credential cannot reach it."""

    def __init__(self, what: ForgeObject, message: str = "") -> None:
        super().__init__(message or f"{what} not found")
        self.what = what


class ForgeRejected(ForgeError):
    """A refusal the forge explained: ``reason`` is one of the named reasons, or the forge's own message.
    ``diagnostic`` is the forge's sanitized answer, carried by a policy refusal — ``protected``, ``method``,
    ``unrebaseable``, or one the forge's own message names — and ``None`` for any other.
    ``rules`` are the branch rules a ``protected`` refusal names, empty when it names none the seam has a word for."""

    AUTH = "auth"
    CONFLICT = "conflict"
    STALE = "stale"
    PROTECTED = "protected"
    METHOD = "method"
    #: The forge refused a rebase landing of this head, not the method (``LandingOptions.cannot_land``).
    UNREBASEABLE = "unrebaseable"

    def __init__(
        self,
        reason: str,
        message: str = "",
        *,
        diagnostic: ForgeDiagnostic | None = None,
        rules: tuple[BranchRule, ...] = (),
    ) -> None:
        super().__init__(f"{reason}: {message}" if message and message != reason else reason)
        self.reason = reason
        self.diagnostic = diagnostic
        self.rules = rules


class ForgeAuthRefused(ForgeRejected):
    """The forge refused the credential the call carried: ``reason`` stays :attr:`ForgeRejected.AUTH`, and
    ``refusal`` says why."""

    def __init__(self, classified: ClassifiedRefusal) -> None:
        super().__init__(ForgeRejected.AUTH, diagnostic=classified.diagnostic)
        self.refusal: AuthRefusal = classified.refusal
        self.diagnostic: ForgeDiagnostic = classified.diagnostic


class ForgeUnavailable(ForgeError):
    """No answer the hub can act on: a refused connection, a timeout, a 5xx."""


class ForgeRateLimited(ForgeUnavailable):
    """An unavailable forge whose answer says when to come back."""

    def __init__(self, resume_at: datetime, message: str = "") -> None:
        super().__init__(message or f"rate limited until {resume_at}")
        self.resume_at = resume_at


class ForgeCapabilityMissing(Exception):
    """The repository's forge does not offer what the operation needs; refused before the call reaches the adapter."""

    def __init__(self, capability: Capability) -> None:
        super().__init__(f"the forge does not offer {capability}")
        self.capability = capability


#: The capability each operation needs, by operation name; ``merge`` is keyed ``merge.<method>``.
OPERATION_CAPABILITY: Mapping[str, Capability] = {
    "branch_tip": Capability.REFS_READ,
    "branch_rules": Capability.REFS_READ,
    "compare": Capability.COMPARE,
    "commit_exists": Capability.COMMITS_READ,
    "commit_evidence": Capability.COMMITS_READ,
    "tree_evidence": Capability.COMMITS_READ,
    "blob_evidence": Capability.COMMITS_READ,
    "changes": Capability.CHANGES_READ,
    "change": Capability.CHANGES_READ,
    "landing_options": Capability.CHANGES_READ,
    "open_change": Capability.CHANGES_OPEN,
    "update_from_base": Capability.CHANGES_UPDATE_FROM_BASE,
    f"merge.{MergeMethod.MERGE}": Capability.CHANGES_MERGE_MERGE,
    f"merge.{MergeMethod.SQUASH}": Capability.CHANGES_MERGE_SQUASH,
    f"merge.{MergeMethod.REBASE}": Capability.CHANGES_MERGE_REBASE,
    "checks": Capability.CHECKS_READ,
    "rerun_check": Capability.CHECKS_RERUN,
    "advance_ref": Capability.REFS_ADVANCE,
    "merge_into": Capability.BRANCHES_MERGE,
    "create_ref": Capability.REFS_CREATE,
    "delete_ref": Capability.REFS_DELETE,
    "recently_closed": Capability.CHANGES_READ,
    "change_checks": Capability.CHECKS_READ,
}


class IForgeRefs(Protocol):
    """Branches, revisions, and commits."""

    async def branch_tip(self, branch: str) -> str | None:
        """The revision ``branch`` points at, or ``None`` when it does not exist."""
        ...

    async def branch_rules(self, branch: str) -> BranchRules:
        """The rules governing what lands on ``branch``, each ``None`` the forge's answer leaves unsettled."""
        ...

    async def compare(self, base: str, head: str, *, complete: bool = False) -> Comparison:
        """With ``complete``, seek all commit parents for immutable revisions.

        Truncation still signals incomplete evidence."""
        ...

    async def commit_exists(self, revision: str) -> CommitPresence:
        """:class:`ForgeUnavailable` when the forge could say neither."""
        ...

    async def commit_evidence(self, revision: str) -> CommitEvidence: ...

    async def tree_evidence(self, revision: str) -> tuple[TreeEntry, ...]:
        """All non-tree entries in an immutable tree; incomplete answers are unavailable."""
        ...

    async def blob_evidence(self, revision: str) -> bytes: ...

    async def advance_ref(self, branch: str, expected: str, revision: str) -> None:
        """Fast-forward ``branch`` from ``expected`` to ``revision``; ``ForgeRejected("stale")`` when it was not at
        ``expected``, ``ForgeRejected("protected")`` when a rule of the repository forbids it."""
        ...

    async def merge_into(self, branch: str, revision: str, message: str) -> str | None:
        """The merge commit on ``branch`` bringing ``revision`` in, ``None`` when ``branch`` already holds it;
        ``ForgeRejected("conflict")`` on a conflict, ``ForgeRejected("protected")`` when a rule forbids it."""
        ...

    async def create_ref(self, branch: str, revision: str) -> None:
        """Create ``branch`` at ``revision``; one already there is no error, one at another revision is
        ``ForgeRejected("stale")``."""
        ...

    async def delete_ref(self, branch: str) -> None:
        """Delete ``branch``; one already gone is no error."""
        ...


class IForgeChanges(Protocol):
    """The changes — pull or merge requests — that carry work into a branch."""

    async def changes(self, state: ChangeListing, base: str, head: str | None = None) -> tuple[Change, ...]:
        """The changes into ``base`` (from ``head`` when named), newest first, bounded and paged."""
        ...

    async def recently_closed(self, base: str, limit: int) -> tuple[Change, ...]:
        """The changes into ``base`` closed or merged, most recently updated first, at most ``limit``; one page."""
        ...

    async def open_change(self, head: str, base: str, title: str, body: str) -> Change: ...

    async def change(self, number: int) -> Change: ...

    async def landing_options(self) -> LandingOptions:
        """The repository's current landing and update choices, independent of credential capabilities."""
        ...

    async def update_from_base(
        self, number: int, expected_head: str, method: UpdateMethod = UpdateMethod.MERGE
    ) -> Update: ...

    async def merge(self, number: int, expected_head: str, method: MergeMethod, message: str) -> str:
        """The landed revision."""
        ...


class IForgeChecks(Protocol):
    """The checks a forge runs on a revision."""

    async def checks(self, ref: str) -> tuple[Check, ...]:
        """Each check on ``ref``, a revision or a branch whose tip the forge reads."""
        ...

    async def change_checks(self, number: int) -> tuple[Check, ...]:
        """The checks that decide whether change ``number`` may merge, read where the forge ran them."""
        ...

    async def rerun_check(self, id: str) -> Rerun:
        """Whether the forge accepted the re-run, and if not, whether it refused because the run is still going."""
        ...


@dataclass(frozen=True)
class RepositoryForge:
    """One repository's forge roles, its credential bound inside, and what its forge offers."""

    repository_id: RepositoryId
    refs: IForgeRefs
    changes: IForgeChanges
    checks: IForgeChecks
    offered: frozenset[Capability]


#: Each resolved repository's forge.
type VisitForges = Mapping[RepositoryId, RepositoryForge]
