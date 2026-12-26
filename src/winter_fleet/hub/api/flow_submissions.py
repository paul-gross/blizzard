"""Flow-submission routes — a chunk's submissions to its flows, with their closures. Gated on
:attr:`~winter_fleet.hub.auth.permissions.Permission.FLEET_VIEW`."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.hub.api import problems, problems_chunks
from winter_fleet.hub.api.access import gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.locators import of_chunk, of_chunk_submission
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.delivery.flows import SubmissionRecord
from winter_fleet.wire.flow_submissions import (
    CapturedLandingTermsView,
    ChunkFlowSubmissionsView,
    FlowSubmissionClosureView,
    FlowSubmissionView,
    SubmissionTurnsPage,
    SubmissionTurnView,
)
from winter_fleet.wire.vocabulary import open_value

router = APIRouter(
    prefix="/api", tags=["flows"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


def _view(record: SubmissionRecord, *, arrival: int) -> FlowSubmissionView:
    closure = record.closure
    return FlowSubmissionView(
        submission_id=record.submission_id,
        node_id=record.node_id,
        epoch=record.epoch,
        generation=record.generation,
        arrival=arrival,
        submitted_at=iso_utc(record.submitted_at),
        flow_ids=list(record.flow_ids),
        terms=[
            CapturedLandingTermsView(
                repository_id=t.repository_id,
                landing_policy=open_value(LandingPolicy, t.landing_policy),
                allow_no_ci=t.allow_no_ci,
                no_ci_grace_seconds=t.no_ci_grace_seconds,
                park_timeout_hours=t.park_timeout_hours,
                landing_position=t.landing_position,
            )
            for t in record.terms
        ],
        closure=None
        if closure is None
        else FlowSubmissionClosureView(outcome=closure.outcome, closed_at=iso_utc(closure.closed_at)),
    )


@router.get(
    "/chunks/{chunk_id}/flow-submissions",
    response_model=ChunkFlowSubmissionsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk))],
)
def list_flow_submissions(chunk_id: str, reads: Viewed) -> ChunkFlowSubmissionsView:
    """Every submission of the chunk's visits, open or closed, in arrival order. Unpaged: the read is bounded by one
    chunk's visits — a submission per hub-node visit generation. ``arrival`` counts the tenant's submissions, or only
    the chunk's own for a caller without ``fleet:view`` across the tenant."""
    if reads.chunks.get(chunk_id) is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    submissions = reads.chunk_views.flows.submissions_of(chunk_id)
    return ChunkFlowSubmissionsView(
        chunk_id=chunk_id,
        items=[
            _view(record, arrival=nth if reads.scope.narrowed else record.arrival)
            for nth, record in enumerate(submissions, start=1)
        ],
    )


@router.get(
    "/chunks/{chunk_id}/flow-submissions/{submission_id}/turns",
    response_model=SubmissionTurnsPage,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk_submission))],
)
def list_submission_turns(
    chunk_id: str,
    submission_id: str,
    reads: Viewed,
    before: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> SubmissionTurnsPage:
    """Turns of one submission, newest ID first; includes turns holding no flows."""
    flows = reads.chunk_views.flows
    if not flows.submission_belongs_to(submission_id, chunk_id):
        raise ProblemHTTPException(partial(problems_chunks.submission_not_found_problem, "unknown submission"))
    rows = flows.turns_page(submission_id, before=before, limit=limit + 1)
    page = rows[:limit]
    return SubmissionTurnsPage(
        items=[
            SubmissionTurnView(
                turn_id=turn.turn_id,
                started_at=iso_utc(turn.started_at),
                ended_at=iso_utc(turn.ended_at) if turn.ended_at is not None else None,
                outcome=turn.outcome,
            )
            for turn in page
        ],
        next_before=page[-1].turn_id if len(rows) > limit else None,
    )
