"""One repository's slice of a ``land`` pass, and where it stands once its policy has stepped it.

:class:`RepoLanding` is what a policy is handed: the repository's resolved record — carrying the policy and landing
position its visit took at its first turn — its submitted commit, its :class:`RepositoryForge`, and the pass's
:class:`LandingRun`, through which every marker and landing is handed to the pass's effects. :data:`RepoState` is the
one answer a policy gives about it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.delivery.actions.forge_auth import forge_auth_escalation
from winter_fleet.hub.delivery.actions.landing.findings import (
    CONFLICT_RECORD,
    ESCALATED_RECORD,
    LANDED_RECORD,
    WAIT,
    DeliveryCause,
    unread_record,
)
from winter_fleet.hub.domain.actions.check_observations import DEFAULT_NO_CI_GRACE_SECONDS
from winter_fleet.hub.domain.actions.effects import (
    ActionEscalation,
    EffectStatus,
    IEffectSink,
    LandingRecord,
    Marker,
    Pass,
)
from winter_fleet.hub.domain.actions.visit import Visit
from winter_fleet.hub.domain.config.repositories import ResolvedRepository
from winter_fleet.hub.domain.graph.actions import RESERVED_WAITS
from winter_fleet.hub.forge.landing import (
    Comparison,
    ComparisonStatus,
    ForgeAuthRefused,
    ForgeNotFound,
    ForgeObject,
    ForgeRateLimited,
    ForgeRejected,
    ForgeUnavailable,
    RepositoryForge,
)

#: The answer a pass gives while anything it waits on is unsettled.
PENDING = FlowOutcome.PENDING.value

_MARKER_PREFIX = "merged/"


class NotRecorded(Exception):
    """A marker the pass needs durable was not recorded: the chunk moved past the visit."""


class LandingFenced(Exception):
    """A merge's landing record was written past the fence: the chunk moved on while it landed."""


class ForgeEscalation(Exception):
    """A forge answer no worker can repair — a rejected credential, a repository the forge does not know."""

    def __init__(self, escalation: ActionEscalation) -> None:
        super().__init__(escalation.detail)
        self.escalation = escalation


class LandedRevisionUnknown(Exception):
    """A landing is confirmed but the revision it landed at cannot be read — no ``merged/<repo>`` marker may
    be written for it, since a guessed revision is worse than none."""


def _caused(record: dict[str, Any], cause: DeliveryCause, answer: str = "") -> dict[str, Any]:
    """``record`` naming ``cause``, and the forge's ``answer`` when it gave one."""
    named = {**record, "cause": str(cause)}
    return {**named, "answer": answer} if answer else named


#: The causes no one repository owns, and so every unfinished repository's when the visit ends on one.
VISIT_WIDE_CAUSES = frozenset({DeliveryCause.FORGE_SILENT, DeliveryCause.LAND_ERROR, DeliveryCause.VISIT_REFUSED})

#: A note's own words, never carried over from an earlier note of the same repository.
_RESTATED = frozenset({"cause", "answer", "detail", "decision", "escalation"})


#: The cause a person's call names in the findings, by its escalation cause; any other is ``held``.
_ESCALATION_CAUSES = {
    EscalationCause.FORGE_AUTH: DeliveryCause.CREDENTIAL,
    EscalationCause.BRANCH_PROTECTED: DeliveryCause.BRANCH_RULE_OTHER,
}


def escalation_cause(escalation: ActionEscalation) -> DeliveryCause:
    return _ESCALATION_CAUSES.get(escalation.cause, DeliveryCause.HELD)


def escalated_record(repo: str, escalation: ActionEscalation) -> dict[str, Any]:
    """The record of a repository whose step asked for a person, naming the escalation's cause and detail."""
    return {
        "repo": repo,
        "decision": ESCALATED_RECORD,
        "cause": str(escalation_cause(escalation)),
        "escalation": str(escalation.cause),
        "detail": escalation.detail,
    }


def _landed_record(repo: str, revision: str, judged: dict[str, Any] | None) -> dict[str, Any]:
    """``repo``'s record once landed, keeping the checks it was ``judged`` on — ``None`` when none were read — and no
    cause."""
    base: dict[str, Any] = judged or {"repo": repo, "checks": None}
    kept = {key: value for key, value in base.items() if key not in {"cause", "answer", "detail"}}
    return {**kept, "decision": LANDED_RECORD, "revision": revision}


@dataclass
class LandingRun:
    """One pass's channels out: its sink, the log lines its ``hub-log.land`` artifact carries, and the findings
    record of each repository it has stepped."""

    visit: Visit
    effects: IEffectSink
    log: list[str] = field(default_factory=list[str])
    #: The latest moment a rate-limited forge said to come back, read by a ``pending`` answer.
    resume_at: datetime | None = None
    #: The newest findings record of each repository this pass stepped, by ``owner/repo``.
    records: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    #: The repositories whose records decided the pass's answer.
    deciding: tuple[str, ...] = ()
    #: The cause the pass ended with when no repository's state names one, and what it says.
    cause: DeliveryCause = DeliveryCause.HELD
    detail: str = ""
    #: The repository whose step is running, still named once it raised.
    stepping: str | None = None

    def note(self, repo: str, state: RepoState) -> None:
        """Keep the findings record ``state`` was judged on, naming its cause; a landed or no-code state keeps none.
        What an earlier note of ``repo`` in this pass read — its change, checks and allowed merge methods — stays
        under the new cause, so a landing's answer adds to the record its readiness was judged on."""
        prior = {key: value for key, value in self.records.get(repo, {}).items() if key not in _RESTATED}
        match state:
            case Waiting(cause=cause, answer=answer, findings=record):
                base = record if record is not None else unread_record(repo, cause, state.reason)
                if record is None and prior:
                    base = {**prior, "decision": WAIT, "detail": state.reason}
                self.records[repo] = _caused({**base, "repo": repo}, cause, answer)
            case Ready(findings=record):
                self.records[repo] = _caused(record or unread_record(repo, DeliveryCause.HELD), DeliveryCause.HELD)
            case AwaitingMerge(change=number, url=url):
                record = unread_record(repo, DeliveryCause.HELD, f"change #{number} awaits a person's merge")
                self.records[repo] = {**prior, **record, "number": number, "url": url or "-"}
            case Conflict(detail=detail, cause=cause, answer=answer, fields=fields):
                record = {**prior, **fields, "repo": repo, "decision": CONFLICT_RECORD, "detail": detail}
                self.records[repo] = _caused(record, cause, answer)
            case Failure(findings=records, cause=cause, answer=answer):
                for record in records:
                    self.records[repo] = _caused({**prior, **record}, cause, answer)
            case Inherited(findings=records):
                for record in records:
                    self.records[repo] = _caused(record, DeliveryCause.CHECK_INHERITED)
            case NeedsPerson(escalation=escalation, fields=fields):
                self.records[repo] = {**prior, **fields, **escalated_record(repo, escalation)}
            case _:
                pass

    async def step[T](self, repo: str, call: Awaitable[T]) -> T:
        """``call``'s answer, ``repo`` named as the stepping repository until it answers."""
        self.stepping = repo
        answer = await call
        self.stepping = None
        return answer

    def decided_by(self, repos: Iterable[str]) -> None:
        self.deciding = tuple(repos)

    def end(self, cause: DeliveryCause, detail: str = "") -> None:
        """Name the cause the pass ended with when it was cut short. A visit-wide cause is every held and unstepped
        repository's; any other is the stepping repository's own, and leaves the rest ``held``."""
        if cause not in VISIT_WIDE_CAUSES and self.stepping is not None:
            kept = {key: value for key, value in self.records.get(self.stepping, {}).items() if key not in _RESTATED}
            self.records[self.stepping] = {**unread_record(self.stepping, cause, detail), **kept}
            self.decided_by((self.stepping,))
        if cause not in VISIT_WIDE_CAUSES:
            cause, detail = DeliveryCause.HELD, f"the pass ended on another repository's `{cause}`: {detail}"
        self.cause, self.detail = cause, detail
        for repo, record in self.records.items():
            if record.get("cause") == DeliveryCause.HELD:
                self.records[repo] = {**record, "cause": str(cause), **({"detail": detail} if detail else {})}

    def visit_cause(self) -> tuple[DeliveryCause, str]:
        """The cause a submitted, unfinished repository the pass never stepped takes: a visit-wide cause the deciding
        repository names, else ``held`` naming that repository's cause; with none deciding, the one the pass ended
        with."""
        for repo in self.deciding:
            if (record := self.records.get(repo)) is not None and "cause" in record:
                cause = DeliveryCause(record["cause"])
                if cause in VISIT_WIDE_CAUSES:
                    return cause, str(record.get("detail", ""))
                return DeliveryCause.HELD, f"{repo} decided this visit with `{cause}`"
        return self.cause, self.detail

    def visit_records(self) -> tuple[dict[str, Any], ...]:
        """Every record the visit ends with: those that decided the answer first, then the rest, then the
        repositories an earlier pass of the visit landed."""
        ordered = {repo: self.records[repo] for repo in self.deciding if repo in self.records} | self.records
        earlier = (
            _landed_record(repo, revision, None)
            for repo, revision in self.visit.visit_landings().items()
            if repo not in ordered
        )
        return (*ordered.values(), *earlier)

    def say(self, line: str) -> None:
        self.log.append(line)

    def hold(self, exc: ForgeUnavailable) -> None:
        """Note a forge that did not answer; a rate limit postpones this pass's next poll to when it lifts."""
        if isinstance(exc, ForgeRateLimited) and (self.resume_at is None or exc.resume_at > self.resume_at):
            self.resume_at = exc.resume_at

    def answer(self, choice: str) -> Pass:
        return Pass(
            choice=choice,
            log=tuple(self.log),
            next_poll_at=self.resume_at if choice in RESERVED_WAITS else None,
        )

    def escalate(self, escalation: ActionEscalation) -> Pass:
        return Pass(choice=None, log=tuple(self.log), escalation=escalation)

    async def post(self, name: str, content: str) -> None:
        """Record marker ``name``, or raise :class:`NotRecorded`."""
        result = await self.effects.record(Marker(name, content))
        if result.status is not EffectStatus.RECORDED:
            raise NotRecorded(f"marker {name!r} was not recorded: {result.detail}")

    async def landed(self, repo: RepoLanding, revision: str) -> None:
        """Hand over ``repo``'s landing at ``revision`` and wait for it; raise :class:`LandingFenced` when it
        was written past the fence."""
        result = await self.effects.record(
            LandingRecord(repository=repo.record.record, repo=repo.repo, revision=revision)
        )
        if result.status is EffectStatus.FENCED:
            raise LandingFenced(f"{repo.repo} landed at {revision}, but {result.detail}")

    async def settle(self, repo: RepoLanding, landed: Landed) -> None:
        """Record ``landed``, then run its follow-up; only the landing itself can raise :class:`LandingFenced`."""
        await self.landed(repo, landed.revision)
        self.records[repo.repo] = _landed_record(repo.repo, landed.revision, self.records.get(repo.repo))
        self.say(f"{repo.repo} landed at {landed.revision}")
        if landed.after is None:
            return
        try:
            await landed.after()
        except (NotRecorded, ForgeEscalation, ForgeRejected, ForgeNotFound, ForgeUnavailable) as exc:
            self.say(f"{repo.repo}: a note after its landing was not written (non-fatal): {exc}")

    def item_lines(self) -> list[str]:
        """``Refs <reference>`` per work item, else its label — never a closing keyword or title."""
        return [
            f"Refs {item['reference']}" if item.get("reference") else str(item["label"])
            for item in self.visit.work_items
        ]


@dataclass(frozen=True)
class RepoLanding:
    """One commit to land and the repository it lands in: its ``owner/repo``, its branch and submitted
    commit, its resolved record — with the terms its visit took — and its forge's roles."""

    run: LandingRun
    repo: str
    branch: str
    commit: str
    record: ResolvedRepository
    forge: RepositoryForge
    #: How a refusal names the forge: its slug and API origin.
    forge_label: str

    @property
    def base_branch(self) -> str:
        return self.record.base_branch

    def no_ci_grace_seconds(self) -> int:
        seconds = self.record.no_ci_grace_seconds
        return DEFAULT_NO_CI_GRACE_SECONDS if seconds is None else seconds

    def marker(self) -> str:
        return f"{_MARKER_PREFIX}{self.repo}"

    async def ask[T](self, call: Awaitable[T]) -> T:
        """``call``'s answer; a rejected credential or a repository the forge does not know raises
        :class:`ForgeEscalation`, since no worker can repair either."""
        where = f"{self.repo} on forge {self.forge_label}"
        try:
            return await call
        except ForgeAuthRefused as exc:
            raise ForgeEscalation(
                forge_auth_escalation(
                    exc,
                    repo=self.repo,
                    forge_label=self.forge_label,
                    record=self.record,
                    chunk_id=self.run.visit.chunk.chunk_id,
                    tenant_id=self.run.visit.tenant_id,
                    public_url=self.run.visit.public_url,
                )
            ) from exc
        except ForgeRejected as exc:
            if exc.reason != ForgeRejected.AUTH:
                raise
            detail = f"{where}: the forge rejected the repository's credential ({exc})"
            raise ForgeEscalation(ActionEscalation(EscalationCause.FORGE_AUTH, detail)) from exc
        except ForgeNotFound as exc:
            if exc.what is not ForgeObject.REPOSITORY:
                raise
            detail = (
                f"{where}: the forge does not know the repository — it does not exist, or cannot be seen with "
                f"this credential ({exc})"
            )
            raise ForgeEscalation(ActionEscalation(EscalationCause.FORGE_CONFIG, detail)) from exc

    async def compare(self, base: str, head: str, *, complete: bool = False) -> Comparison | None:
        """The forge's ``base...head`` comparison; ``None`` when the forge refused it or does not know a
        revision."""
        try:
            call = (
                self.forge.refs.compare(base, head, complete=True) if complete else self.forge.refs.compare(base, head)
            )
            return await self.ask(call)
        except (ForgeRejected, ForgeNotFound):
            return None

    async def base_holds(self, ref: str) -> bool:
        """Whether the base branch already holds every commit on ``ref``; a comparison the forge refused is
        ``False`` — never "there was nothing to land"."""
        comparison = await self.compare(self.base_branch, ref)
        return comparison is not None and comparison.status in {ComparisonStatus.IDENTICAL, ComparisonStatus.BEHIND}

    async def base_tip(self) -> str:
        """The base branch's live tip; any unreadable answer raises :class:`LandedRevisionUnknown`."""
        where = f"{self.repo}:{self.base_branch}"
        try:
            tip = await self.ask(self.forge.refs.branch_tip(self.base_branch))
        except ForgeRejected as exc:
            raise LandedRevisionUnknown(f"could not read {where}'s live tip: {exc}") from exc
        if tip is None:
            raise LandedRevisionUnknown(f"{where} does not exist, so it has no live tip")
        return tip


# --- where one repository stands ------------------------------------------------------------------------------------


@domain_model
@dataclass(frozen=True)
class Landed:
    """The base holds the repository's work; ``merged/<repo>`` records ``revision``."""

    revision: str
    #: Best-effort annotations run only after the landing is durable; a refusal of one never undoes the landing.
    after: Callable[[], Awaitable[None]] | None = None


@domain_model
@dataclass(frozen=True)
class NoCode:
    """The declaration needs no merge, recorded without a landing revision."""


@domain_model
@dataclass(frozen=True)
class Waiting:
    """Something unsettled — checks running, a forge still deciding, an update in flight — and the ``cause`` it would
    end the attempt with. ``findings`` is the record of the checks the wait was judged on, ``None`` when none were
    read; ``answer`` is the forge's sanitized answer, when it gave one."""

    reason: str
    cause: DeliveryCause
    findings: dict[str, Any] | None = None
    answer: str = ""


@domain_model
@dataclass(frozen=True)
class Ready:
    """Prepared for the ordered landing callback, which may land, wait, request a person, find no code, find the
    head is one the repository's landing method cannot land, or meet a refusal only a change can clear.
    ``findings`` is the record of the checks it was judged on, ``None`` when none were read."""

    land: Callable[[], Awaitable[Landed | Waiting | NeedsPerson | AwaitingMerge | NoCode | Conflict | Failure]]
    findings: dict[str, Any] | None = None


@domain_model
@dataclass(frozen=True)
class NeedsFreshReview:
    """The previous change closed before this visit and needs a new review."""


@domain_model
@dataclass(frozen=True)
class AwaitingMerge:
    """A parked change, open, waiting on a person; ``url`` is where it is read, when known."""

    change: int
    url: str = ""


@domain_model
@dataclass(frozen=True)
class Conflict:
    """The base's tip cannot be brought in mechanically, or the repository's landing method cannot land the head.
    ``fields`` are what its findings record names beyond the detail — the change, the allowed merge methods."""

    detail: str
    cause: DeliveryCause
    fields: dict[str, Any] = field(default_factory=dict[str, Any])
    answer: str = ""


@domain_model
@dataclass(frozen=True)
class Failure:
    """A check the repository's own work fails, a refusal only a change can clear, or — ``foreign_head`` — an
    unadmitted head."""

    findings: tuple[dict[str, Any], ...]
    cause: DeliveryCause
    foreign_head: bool = False
    answer: str = ""


@domain_model
@dataclass(frozen=True)
class Inherited:
    """Only checks the base also fails, still red after their one re-run."""

    findings: tuple[dict[str, Any], ...]


@domain_model
@dataclass(frozen=True)
class NeedsPerson:
    """Something no agent can fix; ``escalation`` names its cause and what it is about."""

    escalation: ActionEscalation
    #: What its findings record names beyond the escalation — the change, when there is one.
    fields: dict[str, Any] = field(default_factory=dict[str, Any])


type RepoState = Landed | NoCode | Ready | Waiting | AwaitingMerge | Conflict | Failure | Inherited | NeedsPerson


@domain_model
@dataclass(frozen=True)
class Admitted:
    """A repository whose head its policy has proven, the rest of its step held back until every repository's head
    is: ``proceed`` finishes the step. A head refused anywhere in the chunk fires nothing in any other repository,
    so a pass that refuses one never calls ``proceed``."""

    proceed: Callable[[], Awaitable[RepoState]]
