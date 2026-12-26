"""Decision routes — the anonymous **operator** surface.

``GET /decisions`` lists the open decisions; ``POST /decisions/{id}/resolutions``
records a person's choice first-write-wins. The controller stays read-only over the
store (``bzh:controller-read-only``)."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import chunk_events, problems, problems_chunks
from winter_fleet.hub.api.access import RequestAccess, anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.locators import in_projects, listed_projects, of_decision, store_project
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_label_fields import ProjectLabelFields
from winter_fleet.hub.api.project_labels import ProjectLabels
from winter_fleet.hub.api.project_params import QueryProject
from winter_fleet.hub.api.usernames import Usernames, username_of, username_or_none, usernames
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.chunk.model import DecisionClosed, GateDecision, NotADecisionChoice
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from winter_fleet.hub.domain.execution.decisions import DecisionService
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.wire.completion import CheckResult
from winter_fleet.wire.decision import (
    DecisionChoiceModel,
    DecisionResolutionRequest,
    DecisionResolutionResponse,
    DecisionView,
    OpenDecisionsResponse,
)

router = APIRouter(
    prefix="/api", tags=["decisions"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


def to_decision_view(
    row: GateDecision, runner_names: Mapping[str, str], names: Usernames, project: ProjectLabelFields
) -> DecisionView:
    """Map a :class:`GateDecision` to its wire view, using ``runner_names``, the resolver's current ``names``, and
    ``project``."""
    return DecisionView(
        decision_id=row.decision_id,
        chunk_id=row.chunk_id,
        node_id=row.node_id,
        node_name=row.node_name,
        epoch=row.epoch,
        choices=[
            DecisionChoiceModel(
                name=c.name,
                description=c.description,
                requires_checks=c.requires_checks,
                would_override_red_checks=row.overrides_red_checks(c.name),
            )
            for c in row.choices
        ],
        submitted_at=iso_utc(row.submitted_at),
        resolved_choice=row.resolved_choice,
        resolved_by=username_or_none(names, row.resolved_by),
        resolved_at=iso_utc(row.resolved_at) if row.resolved_at is not None else None,
        transitioned=row.transitioned,
        imposed_by_runner_id=row.imposed_by_runner_id,
        imposed_by_runner_name=runner_names.get(row.imposed_by_runner_id)
        if row.imposed_by_runner_id is not None
        else None,
        check_results=[CheckResult(command=c.command, passed=c.passed) for c in row.check_results],
        overrode_red_checks=row.overrode_red_checks,
        note=row.note,
        **project,
    )


@router.get(
    "/decisions",
    response_model=OpenDecisionsResponse,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def list_decisions(
    project: QueryProject,
    decision_reads: FromDishka[IReadChunkDecisionsRepository],
    runners: FromDishka[IReadRunnerRegistry],
    projects: FromDishka[IReadProjectRepository],
    users: FromDishka[IReadUserRepository],
    access: RequestAccess,
) -> OpenDecisionsResponse:
    """The fleet's open decisions, or only ``?project=``'s. Return the whole pending
    attention set: operators need every gate awaiting a choice, not a page of them. Only the projects ``fleet:view``
    counts in are listed."""
    listed = listed_projects(access, Permission.FLEET_VIEW, project)
    rows = [
        d
        for d in decision_reads.list_open_decisions(project=store_project(listed))
        if in_projects(listed, d.project_id)
    ]
    runner_names = runners.names_for(d.imposed_by_runner_id for d in rows if d.imposed_by_runner_id is not None)
    labels = ProjectLabels.read(projects, (d.project_id for d in rows))
    names = usernames(users, (d.resolved_by for d in rows))
    return OpenDecisionsResponse(
        decisions=[to_decision_view(d, runner_names, names, labels.fields(d.project_id)) for d in rows]
    )


@router.post(
    "/decisions/{decision_id}/resolutions",
    response_model=DecisionResolutionResponse,
    responses={
        status.HTTP_409_CONFLICT: {
            "description": "A lost first-write-wins race, carrying the winning resolution. A decision closed "
            "without a resolution shares the status and answers a bare `{detail}` instead.",
        }
    },
)
@inject_sync
def resolve_decision(
    decision_id: str,
    request: DecisionResolutionRequest,
    decisions: FromDishka[DecisionService],
    decision_reads: FromDishka[IReadChunkDecisionsRepository],
    frames: FromDishka[ChunkFrameLoader],
    events: FromDishka[EventBroker],
    users: FromDishka[IReadUserRepository],
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.GATE_RESOLVE, at=of_decision))],
) -> object:
    """Resolve an open decision, first-write-wins CAS.

    The resolution records the caller's user id; ``resolved_by`` answers with whoever resolved it first, by their
    current username."""
    pre_decision = decision_reads.get_decision(decision_id)
    if pre_decision is None:
        raise ProblemHTTPException(
            partial(problems_chunks.decision_not_found_problem, f"unknown decision {decision_id}")
        )
    change = chunk_events.ChunkChanged.before(frames, pre_decision.chunk_id)
    try:
        result = decisions.resolve(
            pre_decision, choice=request.choice, resolved_by=identity.principal(), note=request.note
        )
    except NotADecisionChoice as exc:
        raise ProblemHTTPException(partial(problems_chunks.not_a_decision_choice_problem, str(exc))) from exc
    except DecisionClosed as exc:
        raise ProblemHTTPException(partial(problems_chunks.decision_closed_problem, str(exc))) from exc
    decision = decision_reads.get_decision(decision_id)
    names = usernames(users, [result.resolved_by])
    if not result.resolved:
        raise ProblemHTTPException(
            partial(
                problems.decision_already_resolved_problem,
                decision_id,
                username_of(names, result.resolved_by),
                (decision.resolved_choice or "") if decision is not None else "",
                (iso_utc(decision.resolved_at) if decision is not None and decision.resolved_at else ""),
            )
        )
    if decision is not None:
        key = f"decision_resolutions:{decision_id}"
        state = frames.state(decision.chunk_id)
        events.publish_decision_resolved(
            decision.chunk_id,
            decision_id,
            key=key,
            project_id=state.chunk.project_id if state.chunk is not None else None,
        )
        chunk_events.ChunkChanged.of(frames, decision.chunk_id, prev_status=change.prev_status).publish_from(
            state, cause="decision-resolved", status="running", key=key
        )
    assert result.resolved and result.resolved_by
    return DecisionResolutionResponse(
        decision_id=decision_id,
        choice=result.choice,
        resolved_by=username_of(names, result.resolved_by),
        resolved_at=(iso_utc(decision.resolved_at) if decision is not None and decision.resolved_at else ""),
        overrode_red_checks=decision.overrode_red_checks if decision is not None else False,
        note=decision.note if decision is not None else None,
    )
