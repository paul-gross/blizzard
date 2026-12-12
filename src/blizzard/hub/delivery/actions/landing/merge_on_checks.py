"""``merge-on-checks`` — lands a repository's commit on its base branch through a change, self-healing: ``behind``
updates the change from its base, ``conflicting`` is a conflict, an unadmitted head is a failure, and anything else
unsettled waits. A head admitted by the shared gate or durable rewrite proof is checked before landing using a
forge-offered method."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from blizzard.foundation.escalation_causes import EscalationCause
from blizzard.foundation.repository_history import RepositoryHistory
from blizzard.hub.delivery.actions.landing.checks import (
    BOUNCE,
    CI_WATCH_STATES,
    LANDED,
    UNLANDED,
    UPDATE,
    Route,
    Verdict,
    branch_rules,
    eligibility,
    explain_final_wait,
    failed_checks,
    read_verdict,
)
from blizzard.hub.delivery.actions.landing.findings import FAILED, FOREIGN, REFUSED_RECORD, WAIT, DeliveryCause
from blizzard.hub.delivery.actions.landing.head_gate import gate_head
from blizzard.hub.delivery.actions.landing.history import Shape, shape
from blizzard.hub.delivery.actions.landing.history import methods as history_methods
from blizzard.hub.delivery.actions.landing.no_code_proof import proves_no_code, record_no_code
from blizzard.hub.delivery.actions.landing.repo import (
    Admitted,
    Conflict,
    Failure,
    ForgeEscalation,
    Landed,
    LandedRevisionUnknown,
    NeedsPerson,
    Ready,
    RepoLanding,
    RepoState,
    Waiting,
)
from blizzard.hub.delivery.actions.landing.rewrite_admission import admits, record_intent
from blizzard.hub.domain.actions.effects import ActionEscalation
from blizzard.hub.domain.chunk.pr_markers import latest_pr_marker, pr_marker_content, pr_marker_name, pr_marker_number
from blizzard.hub.forge.landing import (
    OPERATION_CAPABILITY,
    BranchRule,
    BranchRules,
    Change,
    ChangeListing,
    ChangeState,
    ForgeCapabilityMissing,
    ForgeNotFound,
    ForgeRejected,
    ForgeUnavailable,
    LandingOptions,
    Mergeability,
    Update,
    UpdateMethod,
    UpdateOutcome,
)

# GitHub's PR title limit; longer titles get an ellipsis.
_PR_TITLE_MAX = 256


class PullRequestOpenError(Exception):
    """The forge refused to open the chunk's PR — whether that is a conflict or merely worth another pass is
    the stage's call."""


class PullRequestLookupError(Exception):
    """A read the merged-PR lookup needs failed outright rather than confirming an answer either way. Never
    degrades to "no merged PR here": that reading reopens the exact duplicate the lookup exists to prevent."""


class NothingToLand(Exception):
    """The base already holds the submitted commit and the safe branch head."""


class MergeDidNotLand(Exception):
    """A merge did not land and a re-read confirms the change is still open; the message is the refusal, ``cause``
    what the wait it leaves would end with, and ``answer`` the forge's, when it gave one."""

    def __init__(self, message: str, cause: DeliveryCause = DeliveryCause.MERGE_UNDECIDED, answer: str = "") -> None:
        super().__init__(message)
        self.cause = cause
        self.answer = answer


class MergeMethodRefused(Exception):
    """All repository-allowed landing methods are unusable."""

    def __init__(self, message: str, options: LandingOptions) -> None:
        super().__init__(message)
        self.options = options


class MergeRefused(Exception):
    """A refusal at merge only a change to the branch or to the repository's settings can clear: a ``conflict`` when a
    rebase is its remedy, else a ``failure``."""

    def __init__(
        self,
        message: str,
        cause: DeliveryCause,
        options: LandingOptions,
        *,
        answer: str,
        conflict: bool = False,
        merge_commits: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.cause = cause
        self.options = options
        self.answer = answer
        self.conflict = conflict
        self.merge_commits = merge_commits


#: What an unrebaseable head's detail text opens with.
UNREBASEABLE = "unrebaseable"


class HeadUnrebaseable(Exception):
    """The repository lands by rebase and the forge refused to rebase this head."""

    def __init__(self, options: LandingOptions) -> None:
        super().__init__(f"the forge cannot rebase the head (allowed merge methods: {options.describe()})")
        self.options = options


def unrebaseable_detail(pull: PullRequest, allowed: str) -> str:
    """The one wording both the poll-time and the merge-time bounce give an unrebaseable head."""
    return (
        f"{UNREBASEABLE}: {pull}'s head cannot be rebased onto {pull.change.base}, and the repository lands by rebase "
        f"(allowed merge methods: {allowed}) — rebase the branch onto its base rather than merging the base in"
    )


async def _read_merge_commits(repo: RepoLanding, head: str) -> tuple[str, ...] | None:
    """The merge commits ``head`` carries over the base branch; ``None`` when the comparison is refused or truncated.
    A forge that did not answer raises :class:`ForgeUnavailable`."""
    try:
        comparison = await repo.compare(repo.base_branch, head)
    except ForgeEscalation:
        return None
    if comparison is None or comparison.commits_truncated:
        return None
    return tuple(commit.revision for commit in comparison.commits if len(commit.parents) > 1)


async def merge_commits(repo: RepoLanding, head: str) -> tuple[str, ...] | None:
    """:func:`_read_merge_commits` read only to explain an answer: ``None`` on any failure of the read."""
    try:
        return await _read_merge_commits(repo, head)
    except ForgeUnavailable:
        return None


async def unrebaseable_bounce(pull: PullRequest, allowed: str) -> Conflict:
    """The bounce of a head the forge cannot rebase, naming the branch's merge commits when they could be read."""
    fields: dict[str, Any] = {"number": pull.number, "url": pull.url, "allowed_methods": allowed}
    merges = await merge_commits(pull.target, pull.head_sha)
    if merges:
        fields["merge_commits"] = merges
    return Conflict(unrebaseable_detail(pull, allowed), DeliveryCause.UNREBASEABLE, fields)


#: The cause a branch rule names.
_RULE_CAUSES = {
    BranchRule.LINEAR_HISTORY: DeliveryCause.BRANCH_RULE_LINEAR_HISTORY,
    BranchRule.SIGNATURES: DeliveryCause.BRANCH_RULE_SIGNATURES,
    BranchRule.REVIEW: DeliveryCause.BRANCH_RULE_REVIEW,
    BranchRule.REQUIRED_CHECK: DeliveryCause.BRANCH_RULE_REQUIRED_CHECK,
    BranchRule.OTHER: DeliveryCause.BRANCH_RULE_OTHER,
}


async def _read_rule(repo: RepoLanding, rules: BranchRules | None, revision: str) -> DeliveryCause:
    """The cause a read of the branch's rules explains a refusal naming none by, which ends the attempt. A rule merely
    configured is no proof it refused, so only a rule the refusal could be is named: linear history when the branch
    carries a merge commit, else signatures; ``branch-rule/other`` otherwise."""
    if rules is not None and rules.linear_history and await merge_commits(repo, revision):
        return DeliveryCause.BRANCH_RULE_LINEAR_HISTORY
    if rules is not None and rules.signatures:
        return DeliveryCause.BRANCH_RULE_SIGNATURES
    return DeliveryCause.BRANCH_RULE_OTHER


def pr_title(repo: RepoLanding) -> str:
    """The visit's feature title, or the branch when none resolved, truncated to :data:`_PR_TITLE_MAX`."""
    title = repo.run.visit.feature_title or repo.branch
    if len(title) > _PR_TITLE_MAX:
        title = title[: _PR_TITLE_MAX - 1].rstrip() + "…"
    return title


def pr_body(repo: RepoLanding) -> str:
    """A newly opened PR's body: the work items, the chunk id, and its board link."""
    visit = repo.run.visit
    parts = ["Delivered by blizzard."]
    lines = repo.run.item_lines()
    if lines:
        parts.append("Work items:\n" + "\n".join(f"- {line}" for line in lines))
    parts.append(f"Chunk: {visit.chunk.chunk_id}")
    if visit.public_url:
        parts.append(f"Board: {visit.public_url.rstrip('/')}/board/chunk/{visit.chunk.chunk_id}")
    return "\n\n".join(parts) + "\n"


def _merge_message(repo: RepoLanding) -> str:
    """The merge commit message: the title, then each work item's line."""
    title = repo.run.visit.feature_title or f"blizzard: land {repo.repo}"
    lines = repo.run.item_lines()
    return f"{title}\n\n" + "\n".join(lines) if lines else title


@dataclass(frozen=True)
class PullRequest:
    """One repository's change for the chunk's branch, and the sole owner of the forge's change calls.
    :attr:`change` is the change as of the last read."""

    target: RepoLanding
    change: Change

    @classmethod
    async def of(cls, target: RepoLanding) -> PullRequest:
        """The change for the target's branch: an already-merged one first, so a re-visit recovers a merge
        even when its record was interrupted — then the open one, opening one first when neither exists, then
        read live. Raises :class:`PullRequestOpenError` or :class:`PullRequestLookupError` on a hiccup."""
        merged = await cls.merged_for_branch(target)
        if merged is not None:
            return await cls._record(await cls(target, merged).reread())
        existing = await cls._open_for_branch(target)
        if await cls._already_held(target):
            raise NothingToLand(
                f"{target.repo}:{target.branch} adds no commit {target.base_branch} does not already have"
            )
        if existing is None:
            try:
                existing = await target.ask(
                    target.forge.changes.open_change(
                        target.branch, target.base_branch, pr_title(target), pr_body(target)
                    )
                )
            except (ForgeRejected, ForgeNotFound) as exc:
                existing = await cls._after_refused_open(target, exc)
        pull = await cls._record(cls(target, existing))
        return await pull.reread()

    @classmethod
    async def _after_refused_open(cls, target: RepoLanding, refusal: Exception) -> Change:
        """A refused open means no code only when the base holds the submission and safe head."""
        if await cls._already_held(target):
            raise NothingToLand(
                f"{target.repo}:{target.branch} adds no commit {target.base_branch} does not already have"
            )
        adopted = await cls._open_for_branch(target)
        if adopted is None:
            raise PullRequestOpenError(f"could not open a PR for {target.repo}:{target.branch}: {refusal}")
        return adopted

    @staticmethod
    async def _already_held(target: RepoLanding) -> bool:
        """Only affirmative containment of the submission and a safe live head proves no code is needed."""
        return await proves_no_code(target)

    @classmethod
    async def _record(cls, pull: PullRequest) -> PullRequest:
        """Persist the PR identity before a pass can wait on, reject or merge it — one marker per PR."""
        await pull.target.run.post(
            pr_marker_name(pull.target.repo, pull.number),
            pr_marker_content(pull.target.repo, pull.number, pull.url),
        )
        return pull

    @staticmethod
    async def _listed(target: RepoLanding, listing: ChangeListing) -> tuple[Change, ...]:
        try:
            return await target.ask(target.forge.changes.changes(listing, target.base_branch, target.branch))
        except ForgeRejected as exc:
            raise PullRequestLookupError(f"could not read {target.repo}'s {listing} changes: {exc}") from exc

    @classmethod
    async def _open_for_branch(cls, target: RepoLanding) -> Change | None:
        listed = await cls._listed(target, ChangeListing.OPEN)
        return listed[0] if listed else None

    @classmethod
    async def merged_for_branch(cls, target: RepoLanding) -> Change | None:
        """The already-merged change that landed the submitted commit — else the branch's live tip — into the
        target's own base, or ``None`` when the read confirms there is none: never a same-name change merged
        into a different base, and never a refused read, which raises :class:`PullRequestLookupError`."""
        marker = latest_pr_marker(target.run.visit.markers, target.repo)
        if marker is not None:
            try:
                recorded_change = await target.ask(target.forge.changes.change(pr_marker_number(marker)))
                if (
                    recorded_change.state is ChangeState.MERGED
                    and recorded_change.head == target.branch
                    and recorded_change.base == target.base_branch
                ):
                    return recorded_change
            except (ForgeRejected, ForgeNotFound, ValueError) as exc:
                raise PullRequestLookupError(f"could not read recorded PR for {target.repo}: {exc}") from exc
        candidates = [c for c in await cls._listed(target, ChangeListing.CLOSED) if c.state is ChangeState.MERGED]
        if not candidates:
            return None
        recorded = next((c for c in candidates if c.head_revision == target.commit), None)
        if recorded is not None:
            return recorded
        try:
            live = await target.ask(target.forge.refs.branch_tip(target.branch))
        except ForgeRejected as exc:
            raise PullRequestLookupError(f"could not read {target.repo}:{target.branch}'s live tip: {exc}") from exc
        if live is None:
            return None  # the forge deleted the head branch on merge: the ref is gone, not unreadable
        return next((c for c in candidates if c.head_revision == live), None)

    def __str__(self) -> str:
        return f"{self.target.repo}#{self.number}"

    @property
    def number(self) -> int:
        return self.change.number

    @property
    def merged(self) -> bool:  # ast-grep-ignore: bzh:property-delegates
        return self.change.state is ChangeState.MERGED

    @property
    def mergeability(self) -> Mergeability:
        return self.change.mergeability

    @property
    def head_sha(self) -> str:
        return self.change.head_revision

    @property
    def url(self) -> str:
        return self.change.web_url

    def record(self, decision: str, **fields: Any) -> dict[str, Any]:
        """A findings record for this PR."""
        return {"repo": self.target.repo, "number": self.number, "url": self.url, "decision": decision, **fields}

    async def reread(self) -> PullRequest:
        """The change read live; a read the forge refused raises :class:`PullRequestLookupError`."""
        try:
            return replace(self, change=await self.target.ask(self.target.forge.changes.change(self.number)))
        except (ForgeRejected, ForgeNotFound) as exc:
            raise PullRequestLookupError(f"could not read {self}: {exc}") from exc

    async def update_from_base(self, expected_head: str, method: UpdateMethod) -> Update | None:
        """Ask the forge to bring the change up to its base — guarded on ``expected_head``, so updates never
        stack; ``None`` when the forge no longer knows the change."""
        try:
            return await self.target.ask(self.target.forge.changes.update_from_base(self.number, expected_head, method))
        except ForgeNotFound:
            return None

    async def merge(self, revision: str) -> str:
        """Merge at ``revision`` using a forge-offered method and return the landed commit. A refused merge re-reads the
        change: one already merged is not remerged, one still open raises :class:`MergeDidNotLand`, and one
        merged at an unknown revision :class:`LandedRevisionUnknown`."""
        try:
            options = await self.target.ask(self.target.forge.changes.landing_options())
        except (ForgeRejected, ForgeNotFound) as exc:
            raise MergeDidNotLand(f"could not read landing options: {exc}") from exc
        refusals: list[str] = []
        refusal: ForgeRejected | ForgeNotFound
        methods = options.methods
        if self.target.record.history != RepositoryHistory.ANY:
            methods = history_methods(self.target.record.history, methods)
            if not methods:
                raise ForgeEscalation(
                    ActionEscalation(
                        EscalationCause.FORGE_CONFIG,
                        f"{self}: {self.target.record.history} history requires "
                        f"{'squash' if self.target.record.history == RepositoryHistory.SINGLE_COMMIT else 'rebase'}; "
                        f"allowed methods: {options.describe()}",
                    )
                )
        for method in methods:
            capability = OPERATION_CAPABILITY[f"merge.{method}"]
            if capability not in self.target.forge.offered:
                raise ForgeEscalation(
                    ActionEscalation(
                        EscalationCause.FORGE_CONFIG, f"{self}: forge does not offer {capability} for {method}"
                    )
                )
            try:
                return await self.target.ask(
                    self.target.forge.changes.merge(self.number, revision, method, _merge_message(self.target))
                )
            except ForgeCapabilityMissing as exc:
                raise ForgeEscalation(ActionEscalation(EscalationCause.FORGE_CONFIG, f"{self}: {exc}")) from exc
            except (ForgeRejected, ForgeNotFound) as exc:
                refusal = exc
            landed = await self.reread()
            if landed.merged:
                # A raced merge at another head is never evidence for the checked revision.
                if landed.head_sha != revision:
                    raise MergeDidNotLand(f"merged at a different head {landed.head_sha}")
                if landed.change.merged_revision is None:
                    raise LandedRevisionUnknown(f"{self} merged but no read carries its landed commit")
                return landed.change.merged_revision
            reason = refusal.reason if isinstance(refusal, ForgeRejected) else None
            if landed.head_sha != revision:
                raise MergeDidNotLand(str(refusal), answer=str(refusal))
            if reason == ForgeRejected.UNREBASEABLE:
                # Never the next method (`LandingOptions.cannot_land`).
                raise HeadUnrebaseable(options)
            if isinstance(refusal, ForgeRejected) and reason == ForgeRejected.PROTECTED:
                await self._ruled(refusal, revision, options)
            elif reason != ForgeRejected.METHOD:
                # A stale head or base, or a refusal the forge did not classify: the next poll re-reads the head.
                raise MergeDidNotLand(str(refusal), answer=str(refusal))
            diagnostic = refusal.diagnostic if isinstance(refusal, ForgeRejected) else None
            refusals.append(f"{method}: {refusal}" + (f" ({diagnostic})" if diagnostic else ""))
        allowed = options.describe()
        reasons = "; ".join(refusals) if refusals else "the repository allows no merge methods"
        raise MergeMethodRefused(f"allowed methods: {allowed}; {reasons}", options)

    async def _ruled(self, refusal: ForgeRejected, revision: str, options: LandingOptions) -> None:
        """Decide a ``protected`` refusal at ``revision`` by the rules it names; return only when the next allowed
        method may still land — a linear-history rule refusing this method, on a branch with no merge commit. A
        refusal ending the attempt raises :class:`MergeRefused`, one a poll may still see clear
        :class:`MergeDidNotLand`. Rules it does not name are read, only to say which could have refused."""
        rules, answer = set(refusal.rules), str(refusal)
        if BranchRule.LINEAR_HISTORY in rules:
            try:
                merges = await _read_merge_commits(self.target, revision)
            except ForgeUnavailable as exc:
                self.target.run.hold(exc)
                raise MergeDidNotLand(answer, DeliveryCause.FORGE_SILENT, answer) from exc
            if merges is None or merges:
                cause = DeliveryCause.BRANCH_RULE_LINEAR_HISTORY
                raise MergeRefused(answer, cause, options, answer=answer, conflict=True, merge_commits=merges or ())
        if ended := rules & {BranchRule.SIGNATURES, BranchRule.OTHER}:
            cause = _RULE_CAUSES[BranchRule.SIGNATURES if BranchRule.SIGNATURES in ended else BranchRule.OTHER]
            raise MergeRefused(answer, cause, options, answer=answer)
        if not rules:
            cause = await _read_rule(self.target, await branch_rules(self.target), revision)
            raise MergeRefused(answer, cause, options, answer=answer)
        if BranchRule.LINEAR_HISTORY in rules:
            return
        waits = BranchRule.REVIEW if BranchRule.REVIEW in rules else BranchRule.REQUIRED_CHECK
        raise MergeDidNotLand(answer, _RULE_CAUSES[waits], answer)


class MergeOnChecks:
    """The ``merge-on-checks`` policy: one repository's change found or opened, its head gated, brought up to its
    base when behind, and its checks read; ready once they are green."""

    async def step(self, repo: RepoLanding) -> RepoState | Admitted:
        try:
            return await self._gated(repo)
        except ForgeEscalation as exc:
            return NeedsPerson(exc.escalation)

    async def _gated(self, repo: RepoLanding) -> RepoState | Admitted:
        """The change found or opened and its head gated; an admitted head's checks wait for every other head."""
        run = repo.run
        try:
            pull = await PullRequest.of(repo)
        except NothingToLand as exc:
            run.say(f"{exc} — no code to land")
            return await record_no_code(repo)
        except (LandedRevisionUnknown, PullRequestOpenError, PullRequestLookupError) as exc:
            # A degraded read or a create hiccup is worth another poll — never "not merged".
            run.say(str(exc))
            return Waiting(str(exc), DeliveryCause.MERGE_UNDECIDED)
        except ForgeUnavailable as exc:
            run.hold(exc)
            run.say(f"{repo.repo}: the forge did not answer: {exc}; re-polling")
            return Waiting(str(exc), DeliveryCause.FORGE_SILENT)
        # A merged PR is gated too: one recovered by the live-tip fallback may carry foreign content.
        try:
            gate = await gate_head(repo, pull.head_sha)
            rewrite_admitted = gate.admitted() or await admits(repo, pull.number, pull.head_sha)
        except ForgeUnavailable as exc:
            run.hold(exc)
            run.say(f"{pull}: the forge did not answer: {exc}; re-polling")
            return Waiting(str(exc), DeliveryCause.FORGE_SILENT)
        except (ForgeRejected, ForgeNotFound) as exc:
            run.say(f"{pull}: could not read rewrite evidence: {exc}; re-polling")
            return Waiting(str(exc), DeliveryCause.MERGE_UNDECIDED, answer=str(exc))
        if not rewrite_admitted:
            run.say(f"{pull}'s head {pull.head_sha} is not admitted as submitted work or a proven automatic update")
            foreign = pull.record(FOREIGN, submitted=repo.commit, head=pull.head_sha, offenders=gate.offenders)
            return await _with_methods(pull, Failure((foreign,), DeliveryCause.FOREIGN_HEAD, foreign_head=True))
        return Admitted(lambda: _checked(pull))


async def _checked(pull: PullRequest) -> RepoState:
    """Where a gated change stands on its mergeability and its checks."""
    try:
        return await _with_methods(pull, await _routed(pull))
    except ForgeEscalation as exc:
        return NeedsPerson(exc.escalation)


async def _options(repo: RepoLanding) -> LandingOptions | None:
    """The repository's landing options, or ``None`` when the forge did not give them — never a changed outcome."""
    try:
        return await repo.ask(repo.forge.changes.landing_options())
    except ForgeUnavailable as exc:
        repo.run.hold(exc)
        return None
    except (ForgeEscalation, ForgeRejected, ForgeNotFound):
        # Annotation only: an escalation the read meets is the next routed call's to raise, never this one's.
        return None


async def _with_methods(pull: PullRequest, state: RepoState) -> RepoState:
    """``state`` with the repository's allowed merge methods in its findings when it bounces — a conflict or a
    failure — or is the final pass's wait, which a poll timeout turns into a failure, and which is explained first."""
    final_wait = isinstance(state, Waiting) and pull.target.run.visit.final_pass
    if not isinstance(state, Conflict | Failure) and not final_wait:
        return state
    if isinstance(state, Waiting):
        state = await explain_final_wait(pull.target, state, pull.head_sha)
    if isinstance(state, Conflict):
        named = {"number": pull.number, "url": pull.url, **state.fields}
        if "allowed_methods" not in named:
            options = await _options(pull.target)
            named["allowed_methods"] = options.describe() if options is not None else "not read"
        return replace(state, fields=named)
    options = await _options(pull.target)
    allowed = options.describe() if options is not None else "not read"
    if isinstance(state, Failure):
        return replace(state, findings=tuple({**record, "allowed_methods": allowed} for record in state.findings))
    assert isinstance(state, Waiting)
    return replace(
        state, findings={**pull.record(WAIT, checks=None), **(state.findings or {}), "allowed_methods": allowed}
    )


async def _routed(pull: PullRequest) -> RepoState:
    repo, run = pull.target, pull.target.run
    head_sha = pull.head_sha
    history_base: str | None = None
    if not pull.merged and repo.record.history not in RepositoryHistory:
        return Waiting(f"{pull}: unknown history requirement {repo.record.history!r}", DeliveryCause.MERGE_UNDECIDED)
    if not pull.merged and repo.record.history != RepositoryHistory.ANY:
        try:
            history_base = await repo.base_tip()
            comparison = await repo.compare(history_base, head_sha, complete=True)
        except ForgeUnavailable as exc:
            run.hold(exc)
            return Waiting(str(exc), DeliveryCause.FORGE_SILENT)
        except (ForgeRejected, ForgeNotFound, LandedRevisionUnknown) as exc:
            return Waiting(str(exc), DeliveryCause.MERGE_UNDECIDED, answer=str(exc))
        if comparison is None:
            return Waiting(f"{pull}: incomplete history evidence", DeliveryCause.MERGE_UNDECIDED)
        count = comparison.ahead
        merges = tuple(commit.revision for commit in comparison.commits if len(commit.parents) > 1)
        decision = shape(repo.record.history, comparison)
        if decision is Shape.INCOMPLETE:
            return Waiting(f"{pull}: incomplete history evidence", DeliveryCause.MERGE_UNDECIDED)
        try:
            strict_options = await repo.ask(repo.forge.changes.landing_options())
        except ForgeUnavailable as exc:
            run.hold(exc)
            return Waiting(str(exc), DeliveryCause.FORGE_SILENT)
        except (ForgeRejected, ForgeNotFound) as exc:
            return Waiting(str(exc), DeliveryCause.MERGE_UNDECIDED, answer=str(exc))
        if decision in {Shape.MULTI_COMMIT, Shape.NON_LINEAR}:
            cause = DeliveryCause(decision.value)
            observed = (
                f"{count} head-only commits"
                if decision is Shape.MULTI_COMMIT
                else f"{len(merges)} merge commit{'s' if len(merges) != 1 else ''}"
            )
            allowed = strict_options.describe()
            return Conflict(
                f"{pull}: {repo.record.history} history requires a conforming head; found {observed} "
                f"(allowed merge methods: {allowed})",
                cause,
                {
                    "history": str(repo.record.history),
                    "commit_count": count,
                    "merge_commits": merges,
                    "allowed_methods": allowed,
                },
            )
        if not history_methods(repo.record.history, strict_options.methods):
            return NeedsPerson(
                ActionEscalation(
                    EscalationCause.FORGE_CONFIG,
                    f"{pull}: {repo.record.history} history requires "
                    f"{'squash' if repo.record.history == RepositoryHistory.SINGLE_COMMIT else 'rebase'}; "
                    f"allowed methods: {strict_options.describe()}",
                )
            )
    # Options are read only for a head the forge says it cannot rebase, so an ordinary poll costs no extra read.
    # A dirty change bounces as dirty; the forge reads it as not rebaseable too.
    unrebaseable = pull.change.rebaseable is False and pull.mergeability is not Mergeability.CONFLICTING
    options = await _options(repo) if not pull.merged and unrebaseable else None
    route = Route(
        pull.mergeability,
        merged=pull.merged,
        landed_revision=pull.change.merged_revision,
        unlandable=options is not None
        and (
            replace(options, methods=history_methods(repo.record.history, options.methods))
            if history_base is not None
            else options
        ).cannot_land(pull.change),
    )
    verdict = await read_verdict(repo, head_sha) if route.reads_verdict else None
    route = replace(route, verdict=verdict)
    findings: dict[str, Any] | None = None
    if verdict is not None and verdict.checks is not None:
        findings = pull.record(WAIT, checks=verdict.rows())
    if route.asks_eligibility:
        assert verdict is not None
        eligible = await eligibility(repo, head_sha, verdict)
        if isinstance(eligible, Waiting):
            return replace(eligible, findings=findings)
        if isinstance(eligible, NeedsPerson):
            return eligible
        route = replace(route, admitted_empty=eligible is True)
    decision = route.decision
    state = route.mergeability
    if decision == UNLANDED:
        return Waiting(f"{pull} merged but no read carries its landed commit", DeliveryCause.MERGE_UNDECIDED)
    if decision == LANDED:
        revision = route.landed_revision
        assert revision is not None

        async def recovered() -> Landed:
            return Landed(revision)

        return Ready(recovered)
    if decision == BOUNCE and route.unlandable:
        assert options is not None
        run.say(f"{pull} cannot be landed by the repository's landing method: bouncing")
        return await unrebaseable_bounce(pull, options.describe())
    if decision == BOUNCE:
        return Conflict(f"{pull} is dirty (a real merge conflict)", DeliveryCause.MERGE_CONFLICT)
    if decision == UPDATE:
        # Any refusal other than a named conflict waits — the next poll's state is authoritative.
        try:
            options = await repo.ask(repo.forge.changes.landing_options())
            if history_base is not None and not history_methods(repo.record.history, options.methods):
                return NeedsPerson(
                    ActionEscalation(
                        EscalationCause.FORGE_CONFIG,
                        f"{pull}: {repo.record.history} history requires "
                        f"{'squash' if repo.record.history == RepositoryHistory.SINGLE_COMMIT else 'rebase'}; "
                        f"allowed methods: {options.describe()}",
                    )
                )
            if not options.methods:
                return _no_methods(pull)
            update_method = UpdateMethod.REBASE if history_base is not None else options.update_method
            if update_method is UpdateMethod.REBASE:
                base = await repo.base_tip()
                if history_base is not None and base != history_base:
                    return Waiting(f"{pull}: base moved during history check", DeliveryCause.BEHIND_BASE)
                if not await record_intent(repo, pull.number, head_sha, base):
                    return Conflict(f"{pull} cannot safely prove a rebase onto {base}", DeliveryCause.MERGE_CONFLICT)
            update = await pull.update_from_base(head_sha, update_method)
        except LandedRevisionUnknown as exc:
            return Waiting(str(exc), DeliveryCause.BEHIND_BASE)
        except ForgeUnavailable as exc:
            run.hold(exc)
            run.say(f"{pull} behind — the forge did not answer its update: {exc}; re-polling")
            return Waiting(str(exc), DeliveryCause.BEHIND_BASE)
        except (ForgeRejected, ForgeNotFound) as exc:
            run.say(f"{pull} behind — could not read settings or request an update: {exc}; re-polling")
            return Waiting(str(exc), DeliveryCause.BEHIND_BASE, answer=str(exc))
        answer = update.detail if update is not None else ""
        if update is not None and update.outcome is UpdateOutcome.CONFLICT:
            detail = f"{pull} could not be updated from its base without a conflict"
            return Conflict(detail, DeliveryCause.MERGE_CONFLICT, answer=answer)
        answered = update.outcome if update is not None else "the change was not found"
        run.say(f"{pull} behind — update from its base requested ({answered}); re-polling")
        return Waiting(f"{pull} behind", DeliveryCause.BEHIND_BASE, answer=answer)
    if decision == WAIT:
        # A degraded CI read falls through to the plain wait below.
        if verdict is not None and verdict.decision == FAILED:
            return await _failed(pull, verdict, verdict.failure_rows(await read_verdict(repo, repo.base_branch)))
        run.say(f"{pull} is {state} — not cleanly mergeable yet; re-polling")
        cause = DeliveryCause.CHECKS_PENDING if state in CI_WATCH_STATES else DeliveryCause.MERGE_UNDECIDED
        return Waiting(f"{pull} is {state}", cause, findings)
    # A green verdict, or an empty read the policy admits, at a mergeable or blocked head — eligible.
    return Ready(_merge_at(pull, head_sha, history_base), findings)


async def _failed(pull: PullRequest, verdict: Verdict, checks: list[dict[str, Any]]) -> RepoState:
    """A change whose checks failed: its own failure, or — every failing check inherited from the base — one re-run
    each before it is charged as inherited."""
    return await failed_checks(
        pull.target, pull.head_sha, verdict, checks, {"repo": pull.target.repo, "number": pull.number, "url": pull.url}
    )


def _no_methods(pull: PullRequest) -> Failure:
    """The failure of a repository that allows no merge method."""
    record = pull.record(REFUSED_RECORD, detail="the repository allows no merge methods", allowed_methods="none")
    return Failure((record,), DeliveryCause.METHOD_REFUSED)


_Landing = Landed | Waiting | NeedsPerson | Conflict | Failure


def _merge_at(pull: PullRequest, head_sha: str, history_base: str | None = None) -> Callable[[], Awaitable[_Landing]]:
    async def land() -> _Landing:
        """Merge the change's CURRENT head, which a self-heal update may have advanced past the submitted commit."""
        try:
            if history_base is not None and await pull.target.base_tip() != history_base:
                return Waiting(f"{pull}: base moved during history check", DeliveryCause.MERGE_UNDECIDED)
            return Landed(await pull.merge(head_sha))
        except ForgeUnavailable as exc:
            pull.target.run.hold(exc)
            return Waiting(str(exc), DeliveryCause.FORGE_SILENT)
        except HeadUnrebaseable as exc:
            # The read that let it through raced the forge's own answer: the same bounce the poll gives.
            return await unrebaseable_bounce(pull, exc.options.describe())
        except MergeRefused as exc:
            fields: dict[str, Any] = {"number": pull.number, "url": pull.url, "allowed_methods": exc.options.describe()}
            if exc.conflict:
                detail = f"{pull} carries merge commits a linear-history rule refuses; rebase them away"
                merges = {"merge_commits": exc.merge_commits} if exc.merge_commits else {}
                return Conflict(detail, exc.cause, {**fields, **merges}, answer=exc.answer)
            record = pull.record(REFUSED_RECORD, detail=f"{pull}: a branch rule refused the merge", **fields)
            return Failure((record,), exc.cause, answer=exc.answer)
        except MergeMethodRefused as exc:
            record = pull.record(REFUSED_RECORD, detail=f"{pull}: {exc}", allowed_methods=exc.options.describe())
            return Failure((record,), DeliveryCause.METHOD_REFUSED)
        except ForgeEscalation as exc:
            return NeedsPerson(exc.escalation)
        except MergeDidNotLand as exc:
            # Not an already-merged earlier pass (`merge` absorbs that) — a race worth re-polling.
            return Waiting(f"merge of {pull} did not land ({exc}); will re-poll", exc.cause, answer=exc.answer)
        except (LandedRevisionUnknown, PullRequestLookupError) as exc:
            # Merged, but no read named its commit — the next poll recovers it as already merged.
            return Waiting(f"{exc}; will re-poll", DeliveryCause.MERGE_UNDECIDED)

    return land
