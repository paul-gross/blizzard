"""Question routes — the anonymous **operator** half of the ask/answer rendezvous (#87).

``POST /questions`` lands the durable question row (the chunk derives
``waiting_on_human``); ``POST /questions/{id}/answers`` writes **first-write-wins**
(201 for the winner, 409 carrying the winning answer for a racing loser).
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import chunk_events, problems, problems_chunks
from winter_fleet.hub.api.access import RequestAccess, anywhere, gate, in_body
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.locators import in_projects, listed_projects, of_question, store_project
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_label_fields import ProjectLabelFields
from winter_fleet.hub.api.project_labels import ProjectLabels
from winter_fleet.hub.api.project_params import QueryProject
from winter_fleet.hub.api.usernames import Usernames, username_of, username_or_none, usernames
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import Project
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.chunk.model import NodeQuestion, QuestionClosed, QuestionState
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.execution.questions import AskedQuestion, QuestionService
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.wire.question import AnswerRequest, AnswerResult, QuestionAsked, QuestionView

router = APIRouter(
    prefix="/api", tags=["questions"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


def question_view(
    row: NodeQuestion,
    runner_names: Mapping[str, str],
    names: Usernames,
    project: ProjectLabelFields,
    *,
    superseded_by_restart: bool,
) -> QuestionView:
    """Render a stored question row as its wire view — derived answer + delivery state, the
    asking runner's registered name out of ``runner_names`` and the answerer's current username out of ``names``,
    the caller's batched reads, and the chunk's project labels. A restart is a chunk fact the row does not carry, so
    the caller says whether one answered this question for the system."""
    return QuestionView(
        question_id=row.question_id,
        chunk_id=row.chunk_id,
        node_id=row.node_id,
        session_id=row.session_id,
        harness_id=row.harness_id,
        runner_id=row.runner_id,
        runner_name=runner_names.get(row.runner_id),
        epoch=row.epoch,
        question=row.question,
        options=row.options,
        asked_at=iso_utc(row.asked_at),
        answered=row.answered,
        answer=row.answer,
        answered_by=username_or_none(names, row.answered_by),
        answered_at=iso_utc(row.answered_at) if row.answered_at is not None else None,
        delivered=row.delivered,
        delivered_at=iso_utc(row.delivered_at) if row.delivered_at is not None else None,
        # An answer the runner delivered before the restart was not lost to it, so it is never "superseded".
        superseded=not row.delivered
        and row.state(superseded_by_restart=superseded_by_restart) is QuestionState.SUPERSEDED,
        **project,
    )


def asked_question(fact: QuestionAsked) -> AskedQuestion:
    return AskedQuestion(
        question_id=fact.question_id,
        chunk_id=fact.chunk_id,
        runner_id=fact.runner_id,
        epoch=fact.epoch,
        question=fact.question,
        asked_at=fact.asked_at,
        node_id=fact.node_id,
        session_id=fact.session_id,
        harness_id=fact.harness_id,
        lease_id=fact.lease_id,
        options=tuple(fact.options),
    )


@router.post(
    "/questions",
    status_code=status.HTTP_201_CREATED,
)
@inject_sync
def ask_question(
    fact: QuestionAsked,
    questions: FromDishka[QuestionService],
    records: FromDishka[IReadChunkRecordRepository],
    frames: FromDishka[ChunkFrameLoader],
    events: FromDishka[EventBroker],
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.QUESTION_ANSWER, at=in_body))],
    access: RequestAccess,
) -> dict[str, str]:
    """Land a ``question.asked`` row — the chunk parks ``waiting_on_human``; 409 when fenced out. A chunk the caller
    cannot see answers as an unknown one."""
    chunk = records.get(fact.chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, fact.chunk_id))
    if chunk.project_id is not None:
        access.require(
            Permission.QUESTION_ANSWER,
            Project(chunk.project_id),
            not_found=partial(problems.chunk_not_found_problem, fact.chunk_id),
        )
    change = chunk_events.ChunkChanged.before(frames, fact.chunk_id)
    refusal = questions.record_asked(asked_question(fact), chunk=chunk, by=identity.principal())
    if refusal is not None:
        raise ProblemHTTPException(partial(problems_chunks.question_write_fenced_problem, refusal.detail))
    key = f"questions:{fact.question_id}"
    events.publish_question_asked(fact.chunk_id, fact.question_id, key=key, project_id=chunk.project_id)
    change.publish(cause="question-asked", key=key)
    return {"question_id": fact.question_id}


@router.post("/questions/{question_id}/answers", response_model=AnswerResult, status_code=status.HTTP_201_CREATED)
@inject_sync
def answer_question(
    question_id: str,
    request: AnswerRequest,
    questions: FromDishka[QuestionService],
    question_reads: FromDishka[IReadChunkQuestionsRepository],
    frames: FromDishka[ChunkFrameLoader],
    events: FromDishka[EventBroker],
    users: FromDishka[IReadUserRepository],
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.QUESTION_ANSWER, at=of_question))],
) -> object:
    """Answer a question first-write-wins; 409 carries the winning answer.

    The answer records the caller's user id; ``answered_by`` answers with whoever answered first, by their current
    username."""
    pre_answer = question_reads.get_question(question_id)
    if pre_answer is None:
        raise ProblemHTTPException(partial(problems.question_not_found_problem, question_id))
    change = chunk_events.ChunkChanged.before(frames, pre_answer.chunk_id)
    try:
        outcome = questions.answer(pre_answer, answer=request.answer, answered_by=identity.principal())
    except QuestionClosed as exc:
        raise ProblemHTTPException(partial(problems_chunks.question_closed_problem, str(exc))) from exc
    answerer = username_of(usernames(users, [outcome.answered_by]), outcome.answered_by)
    if not outcome.won:
        # A racing second answer — the loser is told who already answered (the same
        # first-write-wins pattern as a gate decision).
        raise ProblemHTTPException(
            partial(
                problems.question_already_answered_problem,
                outcome.question_id,
                outcome.answer,
                answerer,
                iso_utc(outcome.answered_at),
            )
        )
    result = AnswerResult(
        won=outcome.won,
        question_id=outcome.question_id,
        answer=outcome.answer,
        answered_by=answerer,
        answered_at=iso_utc(outcome.answered_at),
    )
    # The winning answer row alone flips the chunk out of waiting_on_human; the question's
    # own chunk_id never changes, so the pre-answer read already named it — no re-read.
    key = f"question_answers:{question_id}"
    state = frames.state(pre_answer.chunk_id)
    events.publish_question_answered(
        pre_answer.chunk_id,
        question_id,
        key=key,
        project_id=state.chunk.project_id if state.chunk is not None else None,
    )
    chunk_events.ChunkChanged.of(frames, pre_answer.chunk_id, prev_status=change.prev_status).publish_from(
        state, cause="question-answered", key=key
    )
    return result


@router.get(
    "/questions", response_model=list[QuestionView], dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))]
)
@inject_sync
def list_open_questions(
    project: QueryProject,
    question_reads: FromDishka[IReadChunkQuestionsRepository],
    runners: FromDishka[IReadRunnerRegistry],
    projects: FromDishka[IReadProjectRepository],
    users: FromDishka[IReadUserRepository],
    access: RequestAccess,
) -> list[QuestionView]:
    """Every open (unanswered) question across the fleet — the ``hub status`` surface — or only
    ``?project=``'s. Return the whole pending attention set so operators see every
    question awaiting an answer, rather than only one page. Only the projects ``fleet:view`` counts in are listed."""
    listed = listed_projects(access, Permission.FLEET_VIEW, project)
    rows = [
        row
        for row in question_reads.list_open_questions(project=store_project(listed))
        if in_projects(listed, row.project_id)
    ]
    runner_names = runners.names_for(row.runner_id for row in rows)
    labels = ProjectLabels.read(projects, (row.project_id for row in rows))
    names = usernames(users, (row.answered_by for row in rows))
    # A restart answers every open question in its one write, so an unanswered row is never superseded.
    return [
        question_view(row, runner_names, names, labels.fields(row.project_id), superseded_by_restart=False)
        for row in rows
    ]
