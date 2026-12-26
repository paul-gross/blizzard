"""SQLAlchemy adapter for the flows seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only (``bzh:facts-not-status``): a
submission is open while it has no closure, a turn while it has no ``ended_at``; nothing here stores either. Every write
opens on the tenant row's lock (``ScopedConnections.write``), which serializes the tenant's arrivals and closures; the
unique keys are the backstop, not the guard."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Connection, FromClause, Row, Select, Subquery, and_, func, select

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.hub_event_types import FlowChangeKind
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten, OpenSubmission
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.chunk.ports.flow_submissions import IReadChunkFlowSubmissions
from winter_fleet.hub.domain.delivery.flows import (
    NOT_VERDICTS,
    TURN_INTERRUPTED,
    Flow,
    FlowFact,
    FlowLanding,
    FlowOverview,
    FlowResource,
    LandingTerms,
    LandingWrite,
    QueueStanding,
    Submission,
    SubmissionClosure,
    SubmissionRecord,
    Turn,
    TurnEvent,
    VisitStanding,
    Withdrawal,
    flow_lock,
)
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlowViews, IWriteFlows
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction, Transaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_rows import write_landing_rows
from winter_fleet.hub.store.internal.flow_rows import (
    close_submission,
    end_turn,
    fact_of,
    flow_of,
    flows_held,
    flows_landed,
    has_open_turn,
    held_by,
    no_code_records,
    write_event,
    write_facts,
    write_landing,
)
from winter_fleet.hub.store.internal.newest_fact import newer_row_exists, newest_fact_select
from winter_fleet.hub.store.internal.step_start_rows import entered_by_movement, start_visit
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for, connection_in

_sub = s.flow_submissions
_held = s.flow_submission_flows
_closures = s.flow_submission_closures
_turns = s.hub_turns
_facts = s.flow_facts
_terms = s.flow_submission_terms


class FlowStore:
    """Each branch's delivery line: submissions to it, their closures, turns, and the flows' facts."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def open_submissions_from(self, floor: int) -> list[Submission]:
        with self._store.read("open_submissions_from") as conn:
            rows = conn.execute(
                self._store.select(_sub)
                .where(
                    _sub.c.arrival >= floor,
                    ~self._store.exists(_closures, _closures.c.submission_id == _sub.c.submission_id),
                )
                .order_by(_sub.c.arrival)
            ).all()
            return self._submissions(conn, rows, closed={})

    def open_turns(self) -> list[Turn]:
        with self._store.read("open_turns") as conn:
            rows = conn.execute(
                self._store.select(s.hub_turns).where(s.hub_turns.c.ended_at.is_(None)).order_by(s.hub_turns.c.turn_id)
            ).all()
            return [
                Turn(
                    turn_id=r.turn_id,
                    submission_id=r.submission_id,
                    started_at=r.started_at,
                    ended_at=r.ended_at,
                    outcome=r.outcome,
                )
                for r in rows
            ]

    def open_turns_of(self, submission_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> list[Turn]:
        ids = sorted(set(submission_ids))
        if not ids:
            return []
        turns = s.hub_turns
        with connection_in(self._store, transaction, "open_turns_of") as conn:
            rows = [
                r
                for batch in id_batches(ids)
                for r in conn.execute(
                    self._store.select(turns).where(turns.c.submission_id.in_(batch), turns.c.ended_at.is_(None))
                ).all()
            ]
        rows.sort(key=lambda r: r.turn_id)
        return [
            Turn(
                turn_id=r.turn_id,
                submission_id=r.submission_id,
                started_at=r.started_at,
                ended_at=r.ended_at,
                outcome=r.outcome,
            )
            for r in rows
        ]

    def submission_for_visit(
        self, chunk_id: str, *, node_id: str, epoch: int, transaction: Transaction | None = None
    ) -> Submission | None:
        with connection_in(self._store, transaction, "submission_for_visit") as conn:
            row = conn.execute(
                self._store.select(_sub)
                .where(_sub.c.chunk_id == chunk_id, _sub.c.node_id == node_id, _sub.c.epoch == epoch)
                .order_by(_sub.c.generation.desc())
                .limit(1)
            ).first()
            if row is None:
                return None
            outcome = conn.execute(
                self._store.select(_closures, _closures.c.outcome).where(_closures.c.submission_id == row.submission_id)
            ).scalar()
            return self._submissions(conn, [row], closed={row.submission_id: outcome})[0]

    def submissions_of(self, chunk_id: str, *, transaction: ReadTransaction | None = None) -> list[SubmissionRecord]:
        return self.submissions_of_chunks([chunk_id], transaction=transaction).get(chunk_id, [])

    def submissions_of_chunks(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, list[SubmissionRecord]]:
        with connection_in(self._store, transaction, "submissions_of_chunks") as conn:
            joined = self._store.scope_join(
                _sub, _closures, _closures.c.submission_id == _sub.c.submission_id, isouter=True
            )
            rows = [
                row
                for batch in id_batches(sorted(set(chunk_ids)))
                for row in conn.execute(
                    self._store.select(joined, *_sub.c, _closures.c.outcome, _closures.c.closed_at).where(
                        _sub.c.chunk_id.in_(batch)
                    )
                ).all()
            ]
            ids = [r.submission_id for r in rows]
            held = flows_held(conn, ids)
            terms: dict[str, list[LandingTerms]] = {}
            for batch in id_batches(ids):
                for term in conn.execute(
                    self._store.select(_terms).where(_terms.c.submission_id.in_(batch)).order_by(_terms.c.repository_id)
                ):
                    terms.setdefault(term.submission_id, []).append(_terms_of(term))
        # Sorted here, not in SQL: an ORDER BY arrival steers the planner onto the tenant-wide arrival index,
        # where the chunks' own visit index bounds the read to their rows.
        out: dict[str, list[SubmissionRecord]] = {}
        for r in sorted(rows, key=lambda r: r.arrival):
            out.setdefault(r.chunk_id, []).append(
                SubmissionRecord(
                    submission_id=r.submission_id,
                    node_id=r.node_id,
                    epoch=r.epoch,
                    generation=r.generation,
                    arrival=r.arrival,
                    submitted_at=r.submitted_at,
                    closure=None
                    if r.closed_at is None
                    else SubmissionClosure(outcome=r.outcome, closed_at=r.closed_at),
                    flow_ids=tuple(flow.flow_id for flow in held.get(r.submission_id, ())),
                    terms=tuple(terms.get(r.submission_id, ())),
                )
            )
        return out

    def submission_belongs_to(self, submission_id: str, chunk_id: str) -> bool:
        with self._store.read("submission_belongs_to") as conn:
            return (
                conn.execute(
                    self._store.select(_sub, _sub.c.submission_id).where(
                        _sub.c.submission_id == submission_id, _sub.c.chunk_id == chunk_id
                    )
                ).first()
                is not None
            )

    def turns_page(self, submission_id: str, *, before: str | None, limit: int) -> list[Turn]:
        with self._store.read("submission_turns_page") as conn:
            query = self._store.select(_turns).where(_turns.c.submission_id == submission_id)
            if before is not None:
                query = query.where(_turns.c.turn_id < before)
            return [
                Turn(r.turn_id, r.submission_id, r.started_at, r.ended_at, r.outcome)
                for r in conn.execute(query.order_by(_turns.c.turn_id.desc()).limit(limit))
            ]

    def facts_of(self, submission_id: str) -> list[FlowFact]:
        with self._store.read("facts_of") as conn:
            rows = conn.execute(
                self._facts_with_closure()
                .where(s.flow_facts.c.submission_id == submission_id)
                .order_by(s.flow_facts.c.id)
            ).all()
            return [fact_of(r, closure=r.closure) for r in rows]

    def turn_outcomes(self, chunk_id: str, *, node_id: str, epoch: int) -> list[str]:
        with self._store.read("turn_outcomes") as conn:
            joined = self._store.scope_join(_turns, _sub, _turns.c.submission_id == _sub.c.submission_id)
            return list(
                conn.execute(
                    self._store.select(joined, _turns.c.outcome)
                    .where(
                        _sub.c.chunk_id == chunk_id,
                        _sub.c.node_id == node_id,
                        _sub.c.epoch == epoch,
                        _turns.c.ended_at.is_not(None),
                    )
                    .order_by(_turns.c.ended_at.desc(), _turns.c.turn_id.desc())
                ).scalars()
            )

    def visit_standing(self, chunk_id: str, *, node_id: str, epoch: int) -> VisitStanding | None:
        submission = self.submission_for_visit(chunk_id, node_id=node_id, epoch=epoch)
        if submission is None or submission.closed is not None:
            return None
        with self._store.read("visit_standing") as conn:
            joined = self._store.scope_join(_held, _sub, _held.c.submission_id == _sub.c.submission_id)
            counts: dict[str, int] = {}
            for batch in id_batches([flow.flow_id for flow in submission.flows]):
                counts.update(
                    (row.flow_id, row.ahead_count)
                    for row in conn.execute(
                        self._store.select(joined, _held.c.flow_id, func.count().label("ahead_count"))
                        .where(
                            _held.c.flow_id.in_(batch),
                            _sub.c.arrival < submission.arrival,
                            ~self._store.exists(_closures, _closures.c.submission_id == _sub.c.submission_id),
                        )
                        .group_by(_held.c.flow_id)
                    )
                )
            ahead = tuple(counts.get(flow.flow_id, 0) for flow in submission.flows)
            return VisitStanding(
                submission=submission, turning=has_open_turn(conn, submission.submission_id), ahead=ahead
            )

    def flow_overviews(self) -> list[FlowOverview]:
        with self._store.read("flow_overviews") as conn:
            rows = conn.execute(self._store.select(s.flows).order_by(s.flows.c.resource)).all()
            return self._overviews(conn, rows)

    def active_flow_overviews(self, *, since: datetime) -> list[FlowOverview]:
        held = self._store.scope_join(_held, _sub, _held.c.submission_id == _sub.c.submission_id)
        in_line = self._store.exists(held, _held.c.flow_id == s.flows.c.flow_id, self._open())
        recent = self._store.exists(_facts, _facts.c.flow_id == s.flows.c.flow_id, _facts.c.at >= since)
        with self._store.read("active_flow_overviews") as conn:
            rows = conn.execute(self._store.select(s.flows).where(in_line | recent).order_by(s.flows.c.resource)).all()
            return self._overviews(conn, rows)

    def flow_overview(self, flow_id: str) -> FlowOverview | None:
        with self._store.read("flow_overview") as conn:
            rows = conn.execute(self._store.select(s.flows).where(s.flows.c.flow_id == flow_id)).all()
            overviews = self._overviews(conn, rows)
            return overviews[0] if overviews else None

    def record_page(self, flow_id: str, *, before: int | None, limit: int) -> list[FlowFact]:
        with self._store.read("flow_record_page") as conn:
            query = self._facts_with_closure().where(_facts.c.flow_id == flow_id)
            if self._store.scope.narrowed:
                places = self._places([flow_id])
                query = query.add_columns(places.c.place).join(places, places.c.id == _facts.c.id)
                if before is not None:
                    query = query.where(places.c.place < before)
            elif before is not None:
                query = query.where(_facts.c.id < before)
            return [
                fact_of(r, closure=r.closure, place=r.place if self._store.scope.narrowed else None)
                for r in conn.execute(query.order_by(_facts.c.id.desc()).limit(limit)).all()
            ]

    def _places(self, flow_ids: Sequence[str]) -> Subquery:
        """Each fact this scope reads on ``flow_ids``, by ``id``, with its ``place`` in its flow's record counted from
        one. A narrowed scope names a fact by it, since an ``id`` counts every project's facts."""
        place = func.row_number().over(partition_by=_facts.c.flow_id, order_by=_facts.c.id).label("place")
        return self._store.select(_facts, _facts.c.id, place).where(_facts.c.flow_id.in_(flow_ids)).subquery("places")

    def open_submissions_on(
        self, flow_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> list[Submission]:
        with connection_in(self._store, transaction, "open_submissions_on") as conn:
            joined = self._store.scope_join(_sub, _held, _held.c.submission_id == _sub.c.submission_id)
            rows: dict[str, Row[Any]] = {}
            for batch in id_batches(sorted(set(flow_ids))):
                for row in conn.execute(
                    self._store.select(joined, *_sub.c).where(_held.c.flow_id.in_(batch), self._open())
                ).all():
                    rows.setdefault(row.submission_id, row)
            return self._submissions(conn, sorted(rows.values(), key=lambda r: r.arrival), closed={})

    def open_submissions_of(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None, finished: bool = False
    ) -> list[Submission]:
        with connection_in(self._store, transaction, "open_submissions_of") as conn:
            rows = [
                row
                for batch in id_batches(sorted(set(chunk_ids)))
                for row in conn.execute(self._store.select(_sub).where(_sub.c.chunk_id.in_(batch), self._open())).all()
            ]
            return self._submissions(conn, sorted(rows, key=lambda r: r.arrival), closed={}, finished=finished)

    def chunk_records(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, list[FlowFact]]:
        with connection_in(self._store, transaction, "chunk_flow_records") as conn:
            submission_ids = [
                submission_id
                for batch in id_batches(sorted(set(chunk_ids)))
                for submission_id in conn.execute(
                    self._store.select(_sub, _sub.c.submission_id).where(_sub.c.chunk_id.in_(batch))
                ).scalars()
            ]
            facts = [
                fact_of(row, closure=row.closure)
                for batch in id_batches(submission_ids)
                for row in conn.execute(self._facts_with_closure().where(_facts.c.submission_id.in_(batch))).all()
            ]
            facts.sort(key=lambda f: f.id)
            if self._store.scope.narrowed:
                facts = self._placed(conn, facts)
            records: dict[str, list[FlowFact]] = {}
            for fact in facts:
                records.setdefault(fact.chunk_id, []).append(fact)
            return records

    def terms_of(self, submission_id: str) -> dict[str, LandingTerms]:
        with self._store.read("terms_of") as conn:
            rows = conn.execute(
                self._store.select(_terms)
                .where(_terms.c.submission_id == submission_id)
                .order_by(_terms.c.repository_id)
            ).all()
            return {r.repository_id: _terms_of(r) for r in rows}

    def first_turn_at(self, chunk_id: str, *, node_id: str, epoch: int) -> datetime | None:
        with self._store.read("first_turn_at") as conn:
            submissions = list(
                conn.execute(
                    self._store.select(_sub, _sub.c.submission_id).where(
                        _sub.c.chunk_id == chunk_id, _sub.c.node_id == node_id, _sub.c.epoch == epoch
                    )
                ).scalars()
            )
            if not submissions:
                return None
            started: datetime | None = conn.execute(
                self._store.select(_turns, func.min(_turns.c.started_at)).where(_turns.c.submission_id.in_(submissions))
            ).scalar()
            return started

    def submit(
        self,
        chunk_id: str,
        *,
        node_id: str,
        epoch: int,
        generation: int,
        resources: Sequence[FlowResource],
        at: datetime,
        transaction: LockedTransaction,
    ) -> Submission | None:
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        already = conn.execute(
            self._store.select(_sub, _sub.c.submission_id).where(
                _sub.c.chunk_id == chunk_id,
                _sub.c.node_id == node_id,
                _sub.c.epoch == epoch,
                _sub.c.generation == generation,
            )
        ).first()
        if already is not None:
            return None
        # The tenant's newest plus one, read under the tenant row lock the unit opened on.
        arrival = (conn.execute(self._store.select(_sub, func.max(_sub.c.arrival))).scalar() or 0) + 1
        submission_id = Id.mint(IdPrefix.FLOW_SUBMISSION, self._clock).value
        conn.execute(
            self._store.insert(_sub).values(
                submission_id=submission_id,
                chunk_id=chunk_id,
                node_id=node_id,
                epoch=epoch,
                generation=generation,
                arrival=arrival,
                submitted_at=at,
            )
        )
        flows = self._flows_for(conn, resources, at=at)
        if flows:
            conn.execute(
                self._store.insert(_held),
                [{"submission_id": submission_id, "flow_id": flow.flow_id} for flow in flows],
            )
        write_facts(conn, flows, submission_id, chunk_id, kind=FlowChangeKind.SUBMITTED, outcome=None, at=at)
        return Submission(
            submission_id=submission_id,
            chunk_id=chunk_id,
            node_id=node_id,
            epoch=epoch,
            generation=generation,
            arrival=arrival,
            submitted_at=at,
            flows=flows,
        )

    def close(
        self, submission_id: str, *, outcome: Withdrawal, at: datetime, transaction: LockedTransaction
    ) -> tuple[FlowFactWritten, ...] | None:
        conn = connection_for(self._store, transaction)
        chunk_id, flows = held_by(conn, submission_id)
        self._covered(transaction, chunk_id, flows)
        return close_submission(conn, submission_id, outcome=outcome, at=at)

    def take_turn(
        self,
        submission_id: str,
        *,
        terms: Sequence[LandingTerms],
        at: datetime,
        transaction: LockedTransaction,
    ) -> Turn:
        conn = connection_for(self._store, transaction)
        row = conn.execute(self._store.select(_sub).where(_sub.c.submission_id == submission_id)).one()
        flows = flows_held(conn, [submission_id]).get(submission_id, ())
        self._covered(transaction, row.chunk_id, flows)
        turn = Turn(turn_id=Id.mint(IdPrefix.HUB_TURN, self._clock).value, submission_id=submission_id, started_at=at)
        conn.execute(
            self._store.insert(_turns).values(turn_id=turn.turn_id, submission_id=submission_id, started_at=at)
        )
        write_facts(conn, flows, submission_id, row.chunk_id, kind=FlowChangeKind.TURN_STARTED, outcome=None, at=at)
        self._take_terms(conn, row, flows, terms)
        start_visit(
            conn,
            row.chunk_id,
            node_id=row.node_id,
            entered_by=entered_by_movement(conn, row.chunk_id) or f"minted:{row.chunk_id}",
            at=at,
            clock=self._clock,
        )
        return turn

    def open_flow_submissions(
        self, chunk_id: str, *, transaction: Transaction | None = None
    ) -> tuple[OpenSubmission, ...]:
        with connection_in(self._store, transaction, "open_flow_submissions") as conn:
            open_turn = self._store.exists(
                _turns, _turns.c.submission_id == _sub.c.submission_id, _turns.c.ended_at.is_(None)
            )
            rows = conn.execute(
                self._store.select(_sub, _sub.c.submission_id, _sub.c.arrival, open_turn.label("turn_open")).where(
                    _sub.c.chunk_id == chunk_id, self._open()
                )
            ).all()
            return tuple(
                OpenSubmission(submission_id=r.submission_id, turn_open=bool(r.turn_open))
                for r in sorted(rows, key=lambda r: r.arrival)
            )

    def queue_standing(self, submission_id: str, *, transaction: Transaction) -> QueueStanding | None:
        conn = connection_for(self._store, transaction)
        row = conn.execute(self._store.select(_sub).where(_sub.c.submission_id == submission_id)).first()
        if row is None:
            return None
        outcome = conn.execute(
            self._store.select(_closures, _closures.c.outcome).where(_closures.c.submission_id == submission_id)
        ).scalar()
        [submission] = self._submissions(conn, [row], closed={submission_id: outcome})
        flows = submission.flows
        return QueueStanding(
            submission=submission,
            turning=has_open_turn(conn, submission_id),
            busy=bool(flows) and self._busy(conn, flows),
            ahead=frozenset(self._ahead_on(conn, flows, arrival=row.arrival)) if flows else frozenset(),
        )

    def _covered(self, transaction: LockedTransaction, chunk_id: str, flows: Sequence[Flow]) -> None:
        """Refuse a unit that does not lock the submission's chunk and every flow it holds."""
        connection_for(self._store, transaction, chunk=chunk_id)
        for flow in flows:
            connection_for(self._store, transaction, key=flow_lock(flow))

    def end_turn(
        self,
        turn_id: str,
        *,
        outcome: str,
        closure: str | None,
        event: TurnEvent | None,
        at: datetime,
        transaction: LockedTransaction,
    ) -> tuple[FlowFactWritten, ...] | None:
        conn = connection_for(self._store, transaction)
        submission_id = conn.execute(
            self._store.select(_turns, _turns.c.submission_id).where(_turns.c.turn_id == turn_id)
        ).scalar_one_or_none()
        if submission_id is not None:
            chunk_id = conn.execute(
                self._store.select(_sub, _sub.c.chunk_id).where(_sub.c.submission_id == submission_id)
            ).scalar_one()
            connection_for(self._store, transaction, chunk=chunk_id)
        ended = end_turn(conn, turn_id, outcome=outcome, at=at)
        if ended is None:
            return None
        submission_id, written = ended
        if event is not None:
            write_event(conn, event, at=at)
        if closure is not None:
            written += close_submission(conn, submission_id, outcome=closure, at=at) or ()
        return written

    def record_landing(
        self,
        landing: FlowLanding,
        *,
        node_id: str,
        node_name: str,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        repo: str,
        revision: str,
        at: datetime,
        close_decision: CloseEnqueueDecision,
        transaction: LockedTransaction,
    ) -> LandingWrite:
        conn = connection_for(self._store, transaction, chunk=landing.chunk_id)
        refused, wrote, close_skipped = write_landing_rows(
            conn,
            landing.chunk_id,
            node_id=node_id,
            node_name=node_name,
            epoch=epoch,
            admission=admission,
            terminal=terminal,
            repo=repo,
            revision=revision,
            repository_id=landing.flow.repository_id,
            close_decision=close_decision,
            artifact_id=Id.mint(IdPrefix.ARTIFACT, self._clock).value,
            at=at,
        )
        if not wrote:
            return LandingWrite(refused=refused, event_id=None)
        event_id, written = write_landing(conn, landing, revision=revision, at=at)
        return LandingWrite(refused=refused, event_id=event_id, written=written, close_skipped=close_skipped)

    def end_turn_interrupted(
        self, turn_id: str, *, withdrawal: Withdrawal | None, event: TurnEvent, at: datetime
    ) -> tuple[FlowFactWritten, ...] | None:
        with self._store.write("end_turn_interrupted") as conn:
            ended = end_turn(conn, turn_id, outcome=TURN_INTERRUPTED, at=at)
            if ended is None:
                return None
            submission_id, written = ended
            write_event(conn, event, at=at)
            if withdrawal is not None:
                written += close_submission(conn, submission_id, outcome=withdrawal, at=at) or ()
            return written

    def _open(self) -> ColumnElement[bool]:
        """The submission row has no closure."""
        return ~self._store.exists(_closures, _closures.c.submission_id == _sub.c.submission_id)

    def _overviews(self, conn: Connection, rows: Sequence[Row[Any]]) -> list[FlowOverview]:
        """Each flow row with the newest of its record — three batched reads over the flows' ids. The last verdict is
        the newest turn whose answer closed its submission, the rule
        :func:`~winter_fleet.hub.domain.delivery.flows.closed_by_answer` states."""
        flow_ids = [r.flow_id for r in rows]
        newest: dict[str, FlowFact] = {}
        landed: dict[str, FlowFact] = {}
        verdicts: dict[str, FlowFact] = {}
        verdict_from = self._store.scope_join(
            _facts,
            _closures,
            and_(_closures.c.submission_id == _facts.c.submission_id, _closures.c.outcome == _facts.c.outcome),
        )
        for batch in id_batches(flow_ids):
            newest.update(
                # Read for its instant alone: no closure joined, so no verdict.
                (r.flow_id, fact_of(r, closure=None))
                for r in conn.execute(newest_fact_select(self._store, _facts, _facts.c.flow_id, batch)).all()
            )
            landed.update((f.flow_id, f) for f in self._newest_per_flow(conn, _facts, batch, _facts.c.kind == "landed"))
            verdicts.update(
                (f.flow_id, f)
                for f in self._newest_per_flow(
                    conn,
                    verdict_from,
                    batch,
                    _facts.c.kind == "turn-ended",
                    _facts.c.outcome.not_in(sorted(NOT_VERDICTS)),
                )
            )
            if self._store.scope.narrowed:
                self._number(conn, batch, landed, verdicts)
        return [
            FlowOverview(
                flow=flow_of(r),
                newest_at=fact.at if (fact := newest.get(r.flow_id)) is not None else None,
                last_verdict=verdicts.get(r.flow_id),
                last_landing=landed.get(r.flow_id),
            )
            for r in rows
        ]

    def _number(self, conn: Connection, flow_ids: Sequence[str], *newest: dict[str, FlowFact]) -> None:
        """Name each of ``newest``'s facts on ``flow_ids`` by its place in its flow's record (:meth:`_places`)."""
        for facts in newest:
            named = [fact for key, fact in facts.items() if key in flow_ids]
            facts.update({fact.flow_id: fact for fact in self._placed(conn, named)})

    def _placed(self, conn: Connection, facts: Sequence[FlowFact]) -> list[FlowFact]:
        """``facts``, each named by its place in its flow's record (:meth:`_places`)."""
        place_of: dict[int, int] = {}
        for batch in id_batches(sorted({fact.flow_id for fact in facts})):
            places = self._places(batch)
            named = [fact.id for fact in facts if fact.flow_id in batch]
            for ids in id_batches(named):
                found = conn.execute(select(places.c.id, places.c.place).where(places.c.id.in_(ids)))
                place_of.update({row.id: row.place for row in found})
        return [replace(fact, id=place_of[fact.id]) for fact in facts]

    def _newest_per_flow(
        self, conn: Connection, from_: FromClause, flow_ids: Sequence[str], *criteria: ColumnElement[bool]
    ) -> list[FlowFact]:
        """The newest fact per flow among ``flow_ids`` that ``from_`` and ``criteria`` keep."""
        newest = (
            self._store.select(from_, func.max(_facts.c.id).label("id"))
            .where(_facts.c.flow_id.in_(flow_ids), *criteria)
            .group_by(_facts.c.flow_id)
            .subquery()
        )
        return [
            fact_of(r, closure=r.closure)
            for r in conn.execute(self._facts_with_closure().join(newest, _facts.c.id == newest.c.id))
        ]

    def _facts_with_closure(self) -> Select[Any]:
        """Flow fact rows, each with the outcome its submission was closed under as ``closure`` — what a fact's
        verdict reads (:func:`~winter_fleet.hub.domain.delivery.flows.closed_by_answer`)."""
        joined = self._store.scope_join(
            _facts, _closures, _closures.c.submission_id == _facts.c.submission_id, isouter=True
        )
        return self._store.select(joined, *_facts.c, _closures.c.outcome.label("closure"))

    def _take_terms(
        self, conn: Connection, row: Row[Any], flows: Sequence[Flow], candidates: Sequence[LandingTerms]
    ) -> None:
        """Give the submission terms for each repository it holds and has none for: what the visit's newest earlier
        generation took, else its candidate. A repository with neither takes none."""
        held = sorted({flow.repository_id for flow in flows})
        if not held:
            return
        taken = set(
            conn.execute(
                self._store.select(_terms, _terms.c.repository_id).where(_terms.c.submission_id == row.submission_id)
            ).scalars()
        )
        missing = [repository_id for repository_id in held if repository_id not in taken]
        earlier: dict[str, LandingTerms] = {}
        if row.generation > 0 and missing:
            joined = self._store.scope_join(_terms, _sub, _terms.c.submission_id == _sub.c.submission_id)
            rival_terms = _terms.alias("rival_terms")
            rival_sub = _sub.alias("rival_sub")
            # The newest earlier generation of this visit per repository: the competing row is held to the same visit
            # and to earlier generations, so a later or foreign row never knocks out the true winner.
            beaten = newer_row_exists(
                self._store,
                self._store.scope_join(
                    rival_terms, rival_sub, rival_terms.c.submission_id == rival_sub.c.submission_id
                ),
                partition=[(_terms.c.repository_id, rival_terms.c.repository_id)],
                order=[(_sub.c.generation, rival_sub.c.generation)],
                where=and_(
                    rival_sub.c.chunk_id == row.chunk_id,
                    rival_sub.c.node_id == row.node_id,
                    rival_sub.c.epoch == row.epoch,
                    rival_sub.c.generation < row.generation,
                ),
            )
            for batch in id_batches(missing):
                for prior in conn.execute(
                    self._store.select(joined, *_terms.c).where(
                        _sub.c.chunk_id == row.chunk_id,
                        _sub.c.node_id == row.node_id,
                        _sub.c.epoch == row.epoch,
                        _sub.c.generation < row.generation,
                        _terms.c.repository_id.in_(batch),
                        ~beaten,
                    )
                ):
                    earlier.setdefault(prior.repository_id, _terms_of(prior))
        fresh = {candidate.repository_id: candidate for candidate in candidates}
        for repository_id in held:
            if repository_id in taken:
                continue
            chosen = earlier.get(repository_id) or fresh.get(repository_id)
            if chosen is None:
                continue
            conn.execute(
                self._store.insert(_terms).values(
                    submission_id=row.submission_id,
                    repository_id=repository_id,
                    landing_policy=chosen.landing_policy,
                    allow_no_ci=chosen.allow_no_ci,
                    no_ci_grace_seconds=chosen.no_ci_grace_seconds,
                    park_timeout_hours=chosen.park_timeout_hours,
                    landing_position=chosen.landing_position,
                )
            )

    def _busy(self, conn: Connection, flows: Sequence[Flow]) -> bool:
        """Whether any of ``flows`` has an open turn — of any submission holding it, open or closed."""
        joined = self._store.scope_join(_turns, _held, _turns.c.submission_id == _held.c.submission_id)
        return (
            conn.execute(
                self._store.select(joined, _turns.c.turn_id)
                .where(_held.c.flow_id.in_([flow.flow_id for flow in flows]), _turns.c.ended_at.is_(None))
                .limit(1)
            ).first()
            is not None
        )

    def _ahead_on(self, conn: Connection, flows: Sequence[Flow], *, arrival: int) -> set[str]:
        """The open submissions on any of ``flows`` that arrived before ``arrival``."""
        joined = self._store.scope_join(_held, _sub, _held.c.submission_id == _sub.c.submission_id)
        return set(
            conn.execute(
                self._store.select(joined, _sub.c.submission_id).where(
                    _held.c.flow_id.in_([flow.flow_id for flow in flows]),
                    _sub.c.arrival < arrival,
                    ~self._store.exists(_closures, _closures.c.submission_id == _sub.c.submission_id),
                )
            ).scalars()
        )

    def _flows_for(self, conn: Connection, resources: Sequence[FlowResource], *, at: datetime) -> tuple[Flow, ...]:
        """Resolve distinct resources in input order, creating missing flows under the tenant lock."""
        unique = list(dict.fromkeys(resources))
        existing: dict[str, Flow] = {}
        for batch in id_batches(list(dict.fromkeys(resource.resource for resource in unique))):
            existing.update(
                (row.resource, flow_of(row))
                for row in conn.execute(self._store.select(s.flows).where(s.flows.c.resource.in_(batch)))
            )
        created: list[Flow] = []
        for resource in unique:
            if resource.resource not in existing:
                flow = Flow(
                    flow_id=Id.mint(IdPrefix.FLOW, self._clock).value,
                    repository_id=resource.repository_id,
                    branch=resource.branch,
                    created_at=at,
                )
                existing[resource.resource] = flow
                created.append(flow)
        if created:
            conn.execute(
                self._store.insert(s.flows),
                [
                    {
                        "flow_id": f.flow_id,
                        "resource": f.resource,
                        "repository_id": f.repository_id,
                        "branch": f.branch,
                        "created_at": at,
                    }
                    for f in created
                ],
            )
        return tuple(existing[resource.resource] for resource in unique)

    def _submissions(
        self, conn: Connection, rows: Sequence[Row[Any]], *, closed: dict[str, str | None], finished: bool = False
    ) -> list[Submission]:
        """``finished`` also reads the flows each submission landed on or whose repository was resolved as needing no
        code — only the chunk views' places read them, so every other read leaves them empty."""
        held = flows_held(conn, [r.submission_id for r in rows])
        landed = flows_landed(conn, [r.submission_id for r in rows]) if finished else {}
        no_code = no_code_records(conn, [r.chunk_id for r in rows]) if finished else {}
        return [
            Submission(
                submission_id=r.submission_id,
                chunk_id=r.chunk_id,
                node_id=r.node_id,
                epoch=r.epoch,
                generation=r.generation,
                arrival=r.arrival,
                submitted_at=r.submitted_at,
                flows=held.get(r.submission_id, ()),
                closed=closed.get(r.submission_id),
                landed=landed.get(r.submission_id, frozenset()),
                no_code=frozenset(
                    flow.flow_id
                    for flow in held.get(r.submission_id, ())
                    if flow.repository_id in no_code.get(r.chunk_id, frozenset())
                ),
            )
            for r in rows
        ]


def _terms_of(row: Row[Any]) -> LandingTerms:
    return LandingTerms(
        repository_id=row.repository_id,
        landing_policy=row.landing_policy,
        allow_no_ci=row.allow_no_ci,
        no_ci_grace_seconds=row.no_ci_grace_seconds,
        park_timeout_hours=row.park_timeout_hours,
        landing_position=row.landing_position,
    )


_flows_conforms: type[IWriteFlows] = FlowStore
_flow_views_conforms: type[IReadFlowViews] = FlowStore
_chunk_flow_submissions_conforms: type[IReadChunkFlowSubmissions] = FlowStore


def tenant_flows(connections: ScopedConnections, clock: IClock) -> FlowStore:
    """The one place a tenant's delivery-line store is constructed, shared by the registry and the borrowed-connection
    roots."""
    return FlowStore(connections, clock)
