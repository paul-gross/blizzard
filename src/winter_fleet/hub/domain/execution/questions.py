"""The ask/answer domain rule.

Landing the durable question row (the chunk parks at ``waiting_on_human``) and applying
the **first-write-wins** answer — decided under the question's chunk lock, the loser told
who won, with the answer-row primary key as the backstop. Open/answered derives from the
answer row (``bzh:facts-not-status``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import iso_instant
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.accountability.model import Act, Actor, Subject, act_by, person_of
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.chunk.model import AnswerOutcome, Chunk, ChunkFacts, NodeQuestion
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.chunk.ports.questions import IWriteChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.terminal import terminal_under_lock
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.projects.model import ProjectId

_log = get_logger("winter_fleet.hub.questions")


def parse_instant(value: object, fallback: datetime) -> datetime:
    """An ISO-8601 instant coerced to UTC (``bzh:utc-instants``), or ``fallback`` for a missing or
    malformed stamp — a store-and-forward resend carries the naive stamp it buffered."""
    return iso_instant(value) or fallback


@domain_model
@dataclass(frozen=True)
class AskedQuestion:
    """A worker's question, asked from a parked attempt: ``question_id`` is runner-minted,
    ``epoch`` the parked lease's fence, ``session_id`` the dormant session, ``options`` the offered
    choices, and ``asked_at`` the ISO-8601 instant the runner recorded it."""

    question_id: str
    chunk_id: str
    runner_id: str
    epoch: int
    question: str
    asked_at: str
    node_id: str | None = None
    session_id: str | None = None
    harness_id: str | None = None
    lease_id: str | None = None
    options: Sequence[str] = ()


def lost_to(question: NodeQuestion) -> AnswerOutcome | None:
    """The losing outcome an answer to ``question`` meets once it is already answered, naming the
    winning answer; ``None`` while it is still open."""
    if question.answer is None or question.answered_by is None or question.answered_at is None:
        return None
    return AnswerOutcome(
        won=False,
        question_id=question.question_id,
        answer=question.answer,
        answered_by=question.answered_by,
        answered_at=question.answered_at,
    )


class QuestionService:
    """Land questions and answers at the hub."""

    def __init__(
        self,
        *,
        questions: IWriteChunkQuestionsRepository,
        facts: IReadChunkFactsRepository,
        acts: IWriteActRepository,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._questions = questions
        self._facts = facts
        self._acts = acts
        self._transactions = transactions
        self._clock = clock

    def record_asked(self, fact: AskedQuestion, *, chunk: Chunk, by: Actor) -> FenceRefusal | None:
        """Land a ``question.asked`` row on ``chunk``, the one ``fact`` names — the chunk derives ``waiting_on_human`` —
        unless the write fence refuses it (``bzh:epoch-fencing``) or the question has landed already, either of which
        lands nothing. Written in a short unit of its own that locks the chunk (``bzh:short-locked-unit``)."""
        now = self._clock.now()
        asked_at = parse_instant(fact.asked_at, now)
        with self._transactions.begin() as unit:
            locked = unit.lock_chunks([fact.chunk_id])
            if self._questions.get_question(fact.question_id, transaction=locked) is not None:
                return None
            refusal = self._questions.record_question(
                question_id=fact.question_id,
                chunk_id=fact.chunk_id,
                node_id=fact.node_id,
                session_id=fact.session_id,
                harness_id=fact.harness_id,
                runner_id=fact.runner_id,
                epoch=fact.epoch,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=terminal_under_lock(self._facts, fact.chunk_id, transaction=locked),
                claimant=Claimant(fact.runner_id, fact.lease_id),
                question=fact.question,
                options=list(fact.options),
                asked_at=asked_at,
                transaction=locked,
            )
            if refusal is None:
                act = self._act(by, "ask", fact.question_id, fact.chunk_id, chunk.project_id, at=now)
                self._acts.record(act, transaction=locked)
        if refusal is None:
            _log.info("question landed", question_id=fact.question_id, chunk_id=fact.chunk_id)
        return refusal

    def answer(self, question: NodeQuestion, *, answer: str, answered_by: Actor) -> AnswerOutcome:
        """Apply the answer first-write-wins to the loaded ``question`` (``bzh:domain-takes-objects``),
        deciding from the question and its chunk's facts re-read under the chunk's lock in the unit
        that writes it (``bzh:write-reestablishes-read``): an ended chunk's question raises
        :class:`~winter_fleet.hub.domain.chunk.model.QuestionClosed`, and one already answered loses to
        that answer and writes nothing."""
        with self._transactions.begin() as unit:
            locked = unit.lock_chunks([question.chunk_id])
            current = self._questions.get_question(question.question_id, transaction=locked) or question
            facts = ChunkFacts.or_default(self._facts.load_facts(question.chunk_id, transaction=locked))
            current.require_answerable(facts.status())
            outcome = lost_to(current)
            if outcome is None:
                at = self._clock.now()
                outcome = self._questions.answer_question(
                    question.question_id,
                    answer=answer,
                    answered_by=person_of(answered_by),
                    at=at,
                    transaction=locked,
                )
                if outcome.won:
                    act = self._act(
                        answered_by, "answer", question.question_id, question.chunk_id, current.project_id, at=at
                    )
                    self._acts.record(act, transaction=locked)
        _log.info("answer applied", question_id=question.question_id, won=outcome.won, answered_by=outcome.answered_by)
        return outcome

    @staticmethod
    def _act(
        actor: Actor, act: str, question_id: str, chunk_id: str, project_id: ProjectId | None, *, at: datetime
    ) -> Act:
        """``actor``'s ``question.<act>``: a question has no name of its own, so its id names it."""
        subject = Subject("question", question_id, question_id)
        return act_by(
            actor,
            f"question.{act}",
            Permission.QUESTION_ANSWER,
            subject,
            project_id=project_id,
            chunk_id=chunk_id,
            at=at,
        )

    def record_delivered(self, *, question_id: str, chunk_id: str) -> None:
        """Record an ``answer.delivered`` fact — the resume-with-answer ran (board detail)."""
        self._questions.record_answer_delivered(question_id=question_id, chunk_id=chunk_id, at=self._clock.now())
