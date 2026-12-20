"""Runner-reported fact intake — lease mints, escalations, and the rest of the runner's outbound facts.

:class:`FactIngestService` is the batched store-and-forward push — the one runner fact intake —
idempotent against a per-runner **high-water mark**, which each fact's own unit advances by compare-and-set.
Landing each lease mint is what keeps the epoch fence in lockstep across a chunk's successive node-steps. It
holds the **write** chunk seams each fact lands on (``bzh:controller-read-only``) and stamps landing time from
the injected clock."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from winter_fleet.foundation import fact_payloads as bodies
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.event_log import EVENT_LOG_SEVERITY, EventLogKind, narrow_event_log_kind
from winter_fleet.foundation.fact_kinds import (
    ESCALATION_RECORDED,
    LEASE_MINTED,
    QUESTION_ASKED,
    RUNNER_LOCALLY_PAUSED,
)
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.event_log import EventLogService, LoggedEvent
from winter_fleet.hub.domain.chunk.model import (
    PROJECTED_EVENT_KINDS,
    Chunk,
    ChunkFacts,
    NodeQuestion,
    QuestionDelivery,
    person_note,
)
from winter_fleet.hub.domain.chunk.ports.escalations import EscalationWrite, IWriteChunkEscalationsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.chunk.ports.questions import IWriteChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.chunk.ports.runner_requeues import IWriteChunkRunnerRequeuesRepository
from winter_fleet.hub.domain.chunk.ports.usage import IWriteChunkUsageRepository
from winter_fleet.hub.domain.chunk.terminal import terminal_under_lock
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_WARN, RouteToken
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.execution.questions import parse_instant
from winter_fleet.hub.domain.execution.usage_facts import (
    subscription_identity,
    usage_fingerprint,
    usage_miss_reason,
)
from winter_fleet.hub.domain.kernel.high_water import HighWaterConflict
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.runners.registration import RetiredRunnerGuard

_log = get_logger("winter_fleet.hub.facts")

# The chunk-scoped, fence-advancing kinds gated on intake: a fabricated one from a
# non-holder must not advance the fence or open a decision. Runner-scoped kinds are never gated.
_ROUTE_TOKEN_GATED_KINDS = frozenset({LEASE_MINTED, ESCALATION_RECORDED, QUESTION_ASKED})
#: The payloads of the kinds above.
FencedPayload = bodies.LeaseMinted | bodies.EscalationRecorded | bodies.QuestionAskedFactPayload

type FactPayload = (
    FencedPayload
    | bodies.AnswerDelivered
    | bodies.RequeueNoted
    | bodies.PauseReported
    | bodies.UsageRecorded
    | bodies.EventRecorded
    | bodies.UsageSampled
    | bodies.UsageMissed
)


#: What a landing's ``write`` answers once admitted: a row id, the event it logged, or the escalation it wrote.
_Written = int | LoggedEvent | EscalationWrite | None


def _logged(written: _Written) -> LoggedEvent:
    """The event an ``event.recorded`` write answered."""
    if not isinstance(written, LoggedEvent):
        raise TypeError("the write answered no logged event")
    return written


def requires_route_token(kind: str, chunk_id: str | None) -> bool | None:
    """Whether a fact of ``kind`` is route-token gated. ``None`` refuses it outright: a gated
    fact that names no chunk has no route to authorize it against."""
    if kind not in _ROUTE_TOKEN_GATED_KINDS:
        return False
    return True if chunk_id is not None else None


def admitted_event_kind(kind: str, severity: str) -> EventLogKind | None:
    """The event-log kind a runner's ``event.recorded`` lands as — ``None`` for a kind outside
    the closed vocabulary, a kind the log only projects, or a severity other than that kind's own."""
    narrowed = narrow_event_log_kind(kind)
    if narrowed is None or narrowed in PROJECTED_EVENT_KINDS or severity != EVENT_LOG_SEVERITY[narrowed]:
        return None
    return narrowed


@domain_model
@dataclass(frozen=True)
class LocalPause:
    """A runner's local pause or resume, stamped when the runner decided — which may be an outage
    before its buffer drained — and attributed to the operator unless the fact names who."""

    paused: bool
    at: datetime
    by: str
    reason: str | None

    @classmethod
    def of(cls, kind: str, fact: bodies.PauseReported, *, now: datetime) -> LocalPause:
        return cls(
            paused=kind == RUNNER_LOCALLY_PAUSED,
            at=parse_instant(fact.at, now),
            by=fact.by,
            reason=fact.reason,
        )


@domain_model
@dataclass(frozen=True)
class PushedFact:
    """One buffered runner fact: its per-runner ``seq``, its ``noun.verb`` kind, and its
    kind-specific payload."""

    seq: int
    kind: str
    payload: FactPayload | None


@domain_model
@dataclass(frozen=True)
class _DeliveryRefusal:
    """An ``answer.delivered`` the locked unit refused — an unknown, unanswered, mis-addressed or restart-superseded
    question — carrying the detail the answer-specific warning logs."""

    question_id: str
    detail: str


@domain_model
@dataclass(frozen=True)
class _HolderRefusal:
    """A chunk-scoped fact from a runner that does not hold the chunk's live route, read under its chunk's lock."""

    chunk_id: str


@domain_model
@dataclass(frozen=True)
class _Landing:
    """An admitted fact's unfenced write. ``write`` runs in the unit that advances the mark and answers the row id
    the ack carries, or the event it logged (whose row id the ack carries); ``committed`` runs on what ``write``
    answered once the unit commits — a frame published, a line logged — and never when it rolls back
    (``bzh:publish-after-commit``)."""

    write: Callable[[Transaction], _Written]
    committed: Callable[[_Written], object] | None = None


@domain_model
@dataclass(frozen=True)
class _LockedLanding:
    """A fenced :class:`_Landing` whose unit declares ``locks``, the chunk whose row lock it takes: ``write`` runs on
    the token that unit locked, and may answer the fence's refusal or a delivery refusal decided from reads on it."""

    locks: str
    write: Callable[[LockedTransaction], _Written | FenceRefusal | _DeliveryRefusal | _HolderRefusal]
    committed: Callable[[_Written], object] | None = None


@domain_model
@dataclass(frozen=True)
class FactIngestResult:
    """:meth:`FactIngestService.ingest`'s own return — the runner's new high-water mark, the
    pushed seqs partitioned into applied, already applied, and rejected for a non-idempotency
    reason, ``route_ended`` the subset of those refused because the fact's chunk has no live route,
    and per freshly-applied fact the id of the row it wrote. ``row_id_by_seq`` carries an
    entry only for a kind whose own id is not already in its payload."""

    high_water: int
    applied: list[int]
    already_applied: list[int]
    rejected: list[int]
    route_ended: list[int]
    row_id_by_seq: dict[int, int]


class FactIngestService:
    """Apply a runner's batched pushed facts idempotently against its high-water mark. Most facts are
    chunk-scoped and land through one of the seams above; ``fleet`` is here for the runner-scoped ones."""

    def __init__(
        self,
        *,
        facts: IReadChunkFactsRepository,
        chunks: IReadChunkRecordRepository,
        route: IWriteChunkRouteRepository,
        escalations: IWriteChunkEscalationsRepository,
        questions: IWriteChunkQuestionsRepository,
        usage: IWriteChunkUsageRepository,
        runner_requeues: IWriteChunkRunnerRequeuesRepository,
        events: EventLogService,
        fleet: FleetService,
        retired: RetiredRunnerGuard,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._facts = facts
        self._chunks = chunks
        self._route = route
        self._escalations = escalations
        self._questions = questions
        self._usage = usage
        self._runner_requeues = runner_requeues
        self._events = events
        self._fleet = fleet
        self._retired = retired
        self._transactions = transactions
        self._clock = clock

    @property
    def usage(self) -> IWriteChunkUsageRepository:
        return self._usage

    def ingest(
        self,
        runner_id: str,
        pushed: Sequence[PushedFact],
        *,
        route_token_mode: str = ROUTE_TOKEN_WARN,
        runner_name: str | None = None,
    ) -> FactIngestResult:
        """Apply one push of ``runner_id``'s facts. A retired runner is refused with
        :class:`~winter_fleet.hub.domain.runners.registration.RunnerRetired` before its high-water mark is read, so
        nothing lands. ``runner_name`` is the pusher's registered name, carried onto the events the push records.

        Freshness is decided from the mark this push last read or set. Each fresh fact lands in its own unit with
        the mark's advance, which is conditioned on that seq (``bzh:write-reestablishes-read``): an overlapping push
        of the same runner's that moved the mark first rolls the fact back, and this push re-reads the mark and
        decides again from it, so no seq applies twice and the mark never moves back."""
        self._retired.refuse_if_retired(runner_id, action="fact ingest")
        mark = self._route.runner_high_water(runner_id)
        applied: list[int] = []
        already: list[int] = []
        rejected: list[int] = []
        route_ended: list[int] = []
        row_id_by_seq: dict[int, int] = {}

        chunks = self._event_chunks([fact for fact in pushed if fact.seq > mark])
        for fact in sorted(pushed, key=lambda f: f.seq):
            landed: tuple[bool, int | None] = (False, None)
            while fact.seq > mark:
                try:
                    landed = self._apply(
                        runner_id,
                        fact,
                        expected=mark,
                        route_token_mode=route_token_mode,
                        runner_name=runner_name,
                        chunks=chunks,
                    )
                    break
                except HighWaterConflict:
                    # Another push of this runner's moved the mark since this one read it, and the fact's unit
                    # rolled back with its row: decide again against the mark that push left. A mark that did not
                    # move names no such push, and deciding again would only refuse the same way.
                    moved = self._route.runner_high_water(runner_id)
                    if moved == mark:
                        raise
                    mark = moved
            if fact.seq <= mark:
                already.append(fact.seq)
                continue
            ok, row_id = landed
            if not ok:
                # A contract mismatch, not an idempotency skip: do not advance the mark
                # past it, and name it in the ack.
                rejected.append(fact.seq)
                if self._route_ended(fact):
                    route_ended.append(fact.seq)
                continue
            mark = fact.seq
            applied.append(fact.seq)
            if isinstance(fact.payload, bodies.UsageSampled):
                for reason in fact.payload.dropped_windows:
                    _log.warning(
                        "dropped malformed external usage window",
                        runner_id=runner_id,
                        slug=fact.payload.slug,
                        seq=fact.seq,
                        reason=reason,
                    )
            if row_id is not None:
                row_id_by_seq[fact.seq] = row_id

        _log.info(
            "runner facts ingested",
            runner_id=runner_id,
            high_water=mark,
            applied=len(applied),
            already=len(already),
            rejected=len(rejected),
        )
        return FactIngestResult(
            high_water=mark,
            applied=applied,
            already_applied=already,
            rejected=rejected,
            route_ended=route_ended,
            row_id_by_seq=row_id_by_seq,
        )

    def _event_chunks(self, fresh: Sequence[PushedFact]) -> Mapping[str, Chunk]:
        """The chunk each of the push's fresh ``event.recorded`` facts names, in one batched read
        (``bzh:bulk-reconstitution``); a chunk the record no longer holds is absent."""
        chunk_ids = {
            chunk_id
            for fact in fresh
            if isinstance(fact.payload, bodies.EventRecorded) and (chunk_id := fact.payload.chunk_id) is not None
        }
        if not chunk_ids:
            return {}
        return self._chunks.get_many(sorted(chunk_ids))

    def _route_ended(self, fact: PushedFact) -> bool:
        """Whether a rejected fact was refused because its chunk has no live route: a route-token-gated
        kind whose chunk's route is gone, whichever of the gate or the write fence refused it."""
        if not isinstance(fact.payload, FencedPayload):
            return False
        chunk_id = fact.payload.chunk_id
        return requires_route_token(fact.kind, chunk_id) is True and self._route.route_of(chunk_id) is None

    @staticmethod
    def _fenced(kind: str, chunk_id: str, refusal: FenceRefusal) -> tuple[bool, None]:
        """A fact the write fence refused — rejected in the ack like a route-token refusal."""
        _log.warning("fact fenced", kind=kind, chunk_id=chunk_id, detail=refusal.detail)
        return False, None

    def _apply(
        self,
        runner_id: str,
        fact: PushedFact,
        *,
        expected: int,
        route_token_mode: str,
        chunks: Mapping[str, Chunk],
        runner_name: str | None = None,
    ) -> tuple[bool, int | None]:
        """Apply one fact in a unit that advances the mark from ``expected`` to its seq; ``(True, row_id)`` on
        success — ``row_id`` is the freshly-written row's own id only for a kind whose id is not already in its own
        payload (``escalation.recorded``/``event.recorded``), else ``None``. ``(False, None)`` on an unknown kind, a
        route-token rejection, or a write-fence refusal, which advance nothing. Raises :class:`HighWaterConflict`
        when the mark has moved from ``expected``, landing nothing."""
        now = self._clock.now()
        payload = fact.payload
        if payload is None:
            _log.warning("malformed or unknown runner fact", kind=fact.kind, seq=fact.seq, runner_id=runner_id)
            return False, None
        landing = self._landing(
            runner_id,
            fact.kind,
            payload,
            route_token_mode=route_token_mode,
            chunks=chunks,
            runner_name=runner_name,
            now=now,
        )
        if landing is None:
            return False, None
        with self._transactions.begin() as unit:
            transaction: Transaction
            written: _Written | FenceRefusal | _DeliveryRefusal | _HolderRefusal
            if isinstance(landing, _LockedLanding):
                locked = unit.lock_chunks([landing.locks])
                transaction, written = locked, landing.write(locked)
            else:
                transaction, written = unit, landing.write(unit)
            if isinstance(written, FenceRefusal):
                assert isinstance(landing, _LockedLanding)
                return self._fenced(fact.kind, landing.locks, written)
            if isinstance(written, _DeliveryRefusal):
                _log.warning("answer delivery rejected", question_id=written.question_id, detail=written.detail)
                return False, None
            if isinstance(written, _HolderRefusal):
                _log.warning("fact from a runner not holding the route", kind=fact.kind, chunk_id=written.chunk_id)
                return False, None
            self._route.set_runner_high_water(
                runner_id, seq=fact.seq, expected=expected, at=now, transaction=transaction
            )
        if landing.committed is not None:
            landing.committed(written)
        if isinstance(written, LoggedEvent):
            return True, written.row_id
        if isinstance(written, EscalationWrite):
            return True, written.escalation_id
        return True, written

    def _landing(
        self,
        runner_id: str,
        kind: str,
        fact: FactPayload,
        *,
        route_token_mode: str,
        chunks: Mapping[str, Chunk],
        runner_name: str | None,
        now: datetime,
    ) -> _Landing | _LockedLanding | None:
        """The write that lands one fact — the route-token gate decided before its unit opens, on its own
        connection, the answer delivery decided inside its unit — or ``None`` on an unknown kind or a refusal."""
        if isinstance(fact, FencedPayload):
            if not self._route_token_ok(fact.chunk_id, runner_id, fact, mode=route_token_mode):
                return None
            return self._chunk_locked_landing(runner_id, fact, now=now)
        if isinstance(fact, bodies.UsageRecorded):
            # No epoch fence and no route-token gate: trailing-epoch spend is real and attributed to its
            # own epoch (pinned in tests/component/hub/domain/execution/test_usage_facts_ingest.py,
            # tests/component/hub/api/test_fleet_route_token_authz.py).
            return _Landing(
                write=lambda transaction: self._usage.record_usage(
                    fact.chunk_id,
                    node_id=fact.node_id,
                    epoch=fact.epoch,
                    runner_id=runner_id,
                    kind=fact.kind,
                    model=fact.model,
                    harness_id=fact.harness_id,
                    harness_version=fact.harness_version,
                    effort=fact.effort,
                    input_tokens=fact.input_tokens,
                    output_tokens=fact.output_tokens,
                    cache_read_tokens=fact.cache_read_tokens,
                    cache_create_tokens=fact.cache_create_tokens,
                    cost_usd=fact.cost_usd,
                    estimated_cost_usd=fact.estimated_cost_usd,
                    at=now,
                    transaction=transaction,
                )
            )
        if isinstance(fact, bodies.EventRecorded):
            return self._event_landing(runner_id, fact, chunks=chunks, runner_name=runner_name, now=now)
        if isinstance(fact, bodies.RequeueNoted):
            return self._requeue_note_landing(runner_id, fact, now=now)
        if isinstance(fact, bodies.AnswerDelivered):
            # Records that the resume-with-answer ran; derives no status of its own.
            return self._answer_landing(fact.question_id, fact.chunk_id, now=now)
        if isinstance(fact, (bodies.UsageSampled, bodies.UsageMissed)):
            return self._external_usage_landing(runner_id, fact, now=now)
        # Runner-scoped and hub-read-only; stamped as :class:`LocalPause` states.
        pause = LocalPause.of(kind, fact, now=now)
        return _Landing(
            write=lambda transaction: self._fleet.record_local_pause(
                runner_id,
                paused=pause.paused,
                at=pause.at,
                by=pause.by,
                reason=pause.reason,
                transaction=transaction,
            ),
            committed=lambda _: _log.info(
                "runner local pause reported",
                runner_id=runner_id,
                paused=pause.paused,
                by=pause.by,
                reason=pause.reason,
            ),
        )

    def _chunk_locked_landing(
        self,
        runner_id: str,
        fact: FencedPayload,
        *,
        now: datetime,
    ) -> _LockedLanding:
        """A fence-advancing fact's write, under its chunk's row lock, which its unit declares."""
        chunk_id = fact.chunk_id
        claimant = Claimant(runner_id, fact.lease_id)
        if isinstance(fact, bodies.LeaseMinted):
            return _LockedLanding(
                locks=chunk_id,
                write=lambda transaction: self._mint_lease(
                    chunk_id, fact, claimant=claimant, now=now, transaction=transaction
                ),
            )
        if isinstance(fact, bodies.EscalationRecorded):
            return _LockedLanding(
                locks=chunk_id,
                write=lambda transaction: self._escalations.record_escalation(
                    chunk_id,
                    epoch=fact.epoch,
                    admission=EpochAdmission.AT_OR_ABOVE,
                    terminal=terminal_under_lock(self._facts, chunk_id, transaction=transaction),
                    claimant=claimant,
                    takeover_command=fact.takeover_command,
                    wrapped_takeover_command=fact.wrapped_takeover_command,
                    cause=fact.cause,
                    detail=fact.detail,
                    at=now,
                    transaction=transaction,
                ),
            )
        # question.asked — the runner authors the question_id so it can poll the answer back.
        return _LockedLanding(
            locks=chunk_id,
            write=lambda transaction: self._questions.record_question(
                question_id=fact.question_id,
                chunk_id=chunk_id,
                node_id=fact.node_id,
                session_id=fact.session_id,
                harness_id=fact.harness_id,
                runner_id=runner_id,
                epoch=fact.epoch,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=terminal_under_lock(self._facts, chunk_id, transaction=transaction),
                claimant=claimant,
                question=fact.question,
                options=fact.options,
                asked_at=parse_instant(fact.asked_at, now),
                transaction=transaction,
            ),
        )

    def _mint_lease(
        self,
        chunk_id: str,
        fact: bodies.LeaseMinted,
        *,
        claimant: Claimant,
        now: datetime,
        transaction: LockedTransaction,
    ) -> FenceRefusal | None:
        """A ``lease.minted``'s write, refused first when its chunk has ended — the verdict read under the unit's
        chunk lock, ahead of the mint's own epoch and ownership admission."""
        epoch = fact.epoch
        if terminal_under_lock(self._facts, chunk_id, transaction=transaction):
            return FenceRefusal.terminal(epoch)
        return self._route.record_lease_minted(
            chunk_id, epoch=epoch, claimant=claimant, at=now, transaction=transaction
        )

    def _event_landing(
        self,
        runner_id: str,
        fact: bodies.EventRecorded,
        *,
        chunks: Mapping[str, Chunk],
        runner_name: str | None,
        now: datetime,
    ) -> _Landing | None:
        """An ``event.recorded``'s log row, whose ``event-logged`` frame publishes once its unit commits. Neither
        epoch-fenced nor route-token-gated: an event from a fenced-out or dying worker is exactly the signal this
        log exists to surface. ``chunk_id`` is optional."""
        wire_kind = admitted_event_kind(fact.kind, fact.severity)
        if wire_kind is None:
            _log.warning("event fact not admitted to the log", kind=fact.kind)
            return None
        chunk_id = fact.chunk_id
        chunk = chunks.get(chunk_id or "")
        project_id = chunk.project_id if chunk is not None else None
        return _Landing(
            write=lambda transaction: self._events.record(
                kind=wire_kind,
                runner_id=runner_id,
                runner_name=runner_name,
                chunk_id=chunk_id,
                project_id=project_id,
                lease_id=fact.lease_id,
                node_name=fact.node_name,
                message=fact.message,
                detail=fact.detail,
                at=now,
                transaction=transaction,
            ),
            committed=lambda written: self._events.publish(_logged(written)),
        )

    def _external_usage_landing(
        self, runner_id: str, fact: bodies.UsageSampled | bodies.UsageMissed, *, now: datetime
    ) -> _Landing | None:
        """A subscription's sample or miss — advisory, each refreshed in place per ``(runner_id, slug)`` in its own
        table, a miss never touching the sample row."""
        identity = subscription_identity(fact)
        if identity is None:
            return None
        slug, name = identity
        if isinstance(fact, bodies.UsageSampled):
            windows_json = json.dumps(fact.windows)
            sampled_at = parse_instant(fact.sampled_at, now)
            fingerprint = usage_fingerprint(fact)
            return _Landing(
                write=lambda transaction: self._fleet.record_external_usage(
                    runner_id,
                    slug=slug,
                    name=name,
                    sampled_at=sampled_at,
                    windows_json=windows_json,
                    fingerprint=fingerprint,
                    at=now,
                    transaction=transaction,
                ),
                committed=lambda _: _log.info(
                    "runner external usage sample landed", runner_id=runner_id, slug=slug, sampled_at=sampled_at
                ),
            )
        reason = usage_miss_reason(fact)
        if reason is None:
            return None
        missed_at = parse_instant(fact.missed_at, now)
        return _Landing(
            write=lambda transaction: self._fleet.record_external_usage_miss(
                runner_id,
                slug=slug,
                name=name,
                missed_at=missed_at,
                reason=reason,
                at=now,
                transaction=transaction,
            ),
            committed=lambda _: _log.info(
                "runner external usage miss landed", runner_id=runner_id, slug=slug, reason=reason, missed_at=missed_at
            ),
        )

    def _requeue_note_landing(self, runner_id: str, fact: bodies.RequeueNoted, *, now: datetime) -> _LockedLanding:
        """A runner requeue's note, under its chunk's row lock: refused unless ``runner_id`` holds the chunk's live
        route, read under that lock. A blank note writes nothing but still advances the mark. Recorded apart from
        the hub's own requeues, so it derives no status, closes no escalation and spends no retry."""
        chunk_id = fact.chunk_id
        note = person_note(fact.note)
        requeued_at = parse_instant(fact.at, now)

        def write(transaction: LockedTransaction) -> _HolderRefusal | None:
            route = self._route.route_of(chunk_id, transaction=transaction)
            if route is None or route.runner_id != runner_id:
                return _HolderRefusal(chunk_id)
            if note is not None:
                self._runner_requeues.record_runner_requeue(
                    chunk_id, runner_id=runner_id, note=note, requeued_at=requeued_at, at=now, transaction=transaction
                )
            return None

        return _LockedLanding(locks=chunk_id, write=write)

    def _answer_landing(self, question_id: str, chunk_id: str, *, now: datetime) -> _LockedLanding:
        """An ``answer.delivered`` as :meth:`NodeQuestion.delivery` decides, inside the unit that locks the reported
        chunk (``bzh:write-reestablishes-read``) so a restart cannot interleave: written, a replay that writes
        nothing but still advances the mark, or a :class:`_DeliveryRefusal` — rejected in the ack (an unknown
        question too)."""

        def write(transaction: Transaction) -> _DeliveryRefusal | None:
            question: NodeQuestion | None = self._questions.get_question(question_id, transaction=transaction)
            if question is None:
                return _DeliveryRefusal(question_id, "unknown question")
            facts = ChunkFacts.or_default(self._facts.load_facts(question.chunk_id, transaction=transaction))
            delivery, detail = question.delivery(
                chunk_id=chunk_id, superseded_by_restart=facts.restarted_past(question.epoch)
            )
            if delivery is QuestionDelivery.REFUSE:
                return _DeliveryRefusal(question_id, detail or "refused")
            if delivery is QuestionDelivery.RECORD:
                self._questions.record_answer_delivered(
                    question_id=question_id, chunk_id=chunk_id, at=now, transaction=transaction
                )
            return None

        return _LockedLanding(locks=chunk_id, write=write)

    def _route_token_ok(self, chunk_id: str, runner_id: str, fact: FencedPayload, *, mode: str) -> bool:
        """Route-token authorization for a chunk-scoped, fence-advancing fact — the
        buffered-push counterpart of ``src/winter_fleet/hub/domain/execution/apply.py``'s own check. A chunk the
        hub has never minted (``load_facts`` returns ``None``, e.g. a malformed/stale
        payload) falls back to an empty :class:`ChunkFacts`, which
        :class:`RouteToken` already rejects as having no live route."""
        facts = ChunkFacts.or_default(self._facts.load_facts(chunk_id))
        route = self._route.route_of(chunk_id)
        detail = RouteToken(
            facts=facts,
            presented=fact.route_token,
            submission_runner_id=runner_id,
            route_runner_id=route.runner_id if route is not None else None,
        ).rejection(mode=mode)
        if detail is not None:
            _log.warning(
                "route token check rejected buffered fact", chunk_id=chunk_id, runner_id=runner_id, detail=detail
            )
            return False
        return True
