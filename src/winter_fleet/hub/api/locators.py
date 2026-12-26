"""The ``of_*`` locators a gate is declared ``at``: each reads the one record a route's path names and answers the
project it lives in, with the ``404`` the route answers for that record when it is missing — so a record in a project
the caller does not reach answers exactly as a missing one (``src/winter_fleet/hub/api/access.py``). A locator
answers :class:`~winter_fleet.hub.api.access.Missing`, with that same ``404``, for a record that does not exist, so a
missing and a hidden record take one path; it answers ``None`` only where the route refuses an absence of its own."""

from __future__ import annotations

from functools import partial

from dishka.integrations.fastapi import FromDishka, inject_sync

from winter_fleet.auth_core import Permission
from winter_fleet.hub.api import problems, problems_admin, problems_chunks, problems_garden
from winter_fleet.hub.api.access import Access, Located, Missing, RequestAccess
from winter_fleet.hub.api.problem_exceptions import ProblemFactory, ProblemHTTPException
from winter_fleet.hub.api.work_source_params import source_key
from winter_fleet.hub.auth.reach import AllProjects, Project
from winter_fleet.hub.domain.cadence.ports import IReadCadenceRepository
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.work_sources import IReadWorkSourceRepository
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlowViews
from winter_fleet.hub.domain.garden.findings.model import IReadFindingRepository
from winter_fleet.hub.domain.garden.proposals.model import IReadGardenProposalRepository
from winter_fleet.hub.domain.garden.routines import IReadRoutineRepository
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry


def chunk_located(records: IReadChunkRecordRepository, chunk_id: str) -> Located | None:
    """Where ``chunk_id`` lives, or ``None`` when no such chunk exists."""
    chunk = records.get(chunk_id)
    if chunk is None or chunk.project_id is None:
        return None
    return Located(chunk.project_id, partial(problems.chunk_not_found_problem, chunk_id))


@inject_sync
def of_chunk(chunk_id: str, records: FromDishka[IReadChunkRecordRepository]) -> Located | Missing:
    """The project of the chunk ``{chunk_id}`` names."""
    return chunk_located(records, chunk_id) or Missing(partial(problems.chunk_not_found_problem, chunk_id))


def finding_located(findings: IReadFindingRepository, finding_ids: list[str]) -> list[Located | None]:
    """Where each of ``finding_ids`` lives, in order — ``None`` for one that does not exist — from one batched read."""
    by_id = findings.get_many(finding_ids)
    return [
        None
        if (found := by_id.get(finding_id)) is None
        else Located(
            ProjectId(found.project_id),
            partial(problems_chunks.finding_not_found_problem, f"unknown finding {finding_id}"),
        )
        for finding_id in finding_ids
    ]


@inject_sync
def of_finding(finding_id: str, findings: FromDishka[IReadFindingRepository]) -> Located | Missing:
    """The project of the finding ``{finding_id}`` names."""
    (located,) = finding_located(findings, [finding_id])
    return located or Missing(partial(problems_chunks.finding_not_found_problem, f"unknown finding {finding_id}"))


def proposal_located(proposals: IReadGardenProposalRepository, proposal_id: str) -> Located | None:
    """Where ``proposal_id`` lives, or ``None`` when no such garden proposal exists."""
    proposal = proposals.get(proposal_id)
    if proposal is None:
        return None
    return Located(
        ProjectId(proposal.project_id),
        partial(problems_garden.garden_proposal_not_found_problem, f"unknown garden proposal {proposal_id}"),
    )


@inject_sync
def of_proposal(proposal_id: str, proposals: FromDishka[IReadGardenProposalRepository]) -> Located | Missing:
    """The project of the garden proposal ``{proposal_id}`` names."""
    return proposal_located(proposals, proposal_id) or Missing(
        partial(problems_garden.garden_proposal_not_found_problem, f"unknown garden proposal {proposal_id}")
    )


@inject_sync
def of_routine(routine_id: str, routines: FromDishka[IReadRoutineRepository]) -> Located | Missing:
    """The project of the routine ``{routine_id}`` names."""
    routine = routines.get(routine_id)
    not_found = partial(problems_garden.routine_not_found_problem, f"unknown routine {routine_id}", 404)
    if routine is None:
        return Missing(not_found)
    return Located(ProjectId(routine.project_id), not_found)


@inject_sync
def of_cadence(cadence_id: str, cadences: FromDishka[IReadCadenceRepository]) -> Located | Missing:
    """The project of the cadence ``{cadence_id}`` names."""
    cadence = cadences.get(cadence_id)
    not_found = partial(problems_garden.cadence_not_found_problem, f"unknown cadence {cadence_id}")
    if cadence is None:
        return Missing(not_found)
    return Located(ProjectId(cadence.project_id), not_found)


def flow_not_found(flow_id: str) -> ProblemFactory:
    return partial(problems_chunks.flow_not_found_problem, f"unknown flow {flow_id}")


@inject_sync
def of_flow(
    flow_id: str, access: RequestAccess, flows: FromDishka[IReadFlowViews], links: FromDishka[IReadProjectLinks]
) -> Located | Missing | None:
    """A project linking the repository of the flow ``{flow_id}`` names: one where ``fleet:view`` counts, else the
    first the caller reaches. A flow none of theirs links answers as an unknown one. ``None``, with nothing read, for a
    caller who views the whole tenant."""
    if isinstance(access.where(Permission.FLEET_VIEW), AllProjects):
        return None
    not_found = flow_not_found(flow_id)
    found = flows.flow_overview(flow_id)
    if found is None:
        return Missing(not_found)
    reached = links.repositories_of_projects(access.reached())
    linking = sorted(
        project_id
        for project_id, project_links in reached.items()
        if any(link.repository_id == found.flow.repository_id for link in project_links)
    )
    if not linking:
        raise access.refusing(ProblemHTTPException(not_found), Permission.FLEET_VIEW)
    viewed = [each for each in linking if access.allows(Permission.FLEET_VIEW, Project(each))]
    return Located((viewed or linking)[0], not_found)


def listed_projects(access: Access, verb: Permission, named: ProjectId | None) -> AllProjects | frozenset[ProjectId]:
    """The projects a listing gated ``anywhere`` reads: the one ``?project=`` names — answered as an unknown query
    project when the caller does not see it, ``403`` when ``verb`` does not count there — else every project
    ``verb`` counts in."""
    if named is None:
        return access.where(verb)
    access.require(verb, Project(named), not_found=partial(problems.unknown_query_project_problem, str(named)))
    return frozenset({named})


def listed_project(access: Access, verb: Permission, named: ProjectId | None) -> ProjectId | None:
    """The one project ``?project=`` narrows a listing read through the request's narrowed reads to, refused as
    :func:`listed_projects` refuses it; ``None`` for every project those reads hold."""
    listed_projects(access, verb, named)
    return named


def store_project(projects: AllProjects | frozenset[ProjectId]) -> ProjectId | None:
    """The one project filter a store applies for ``projects``: ``None`` for every project, or for several, which
    :func:`in_projects` narrows after the read."""
    if isinstance(projects, frozenset) and len(projects) == 1:
        (only,) = projects
        return only
    return None


def in_projects(projects: AllProjects | frozenset[ProjectId], project_id: str | None) -> bool:
    """Whether a record of ``project_id`` falls within ``projects``."""
    return isinstance(projects, AllProjects) or (project_id is not None and ProjectId(project_id) in projects)


@inject_sync
def of_work_item(
    source: str,
    ref: str,
    source_records: FromDishka[IReadWorkSourceRepository],
    registry: FromDishka[IWorkSourceRegistry],
    items: FromDishka[IReadWorkItemRepository],
) -> Located | Missing | None:
    """The project of the work item ``{source}/{ref}`` names. ``None`` for an unknown source and for a source with no
    editor, which the route refuses as its own whatever the item; an item the source never allocated answers its
    ``404``, as one of a project the caller does not reach does."""
    key = source_key(source, source_records)
    if key is None or registry.editor(key) is None:
        return None
    not_found = partial(problems_admin.work_item_not_found_problem, f"no {key}:{ref} work item exists")
    item = items.get(key, ref)
    if item is None or item.project_id is None:
        return Missing(not_found)
    return Located(item.project_id, not_found)


@inject_sync
def of_question(question_id: str, questions: FromDishka[IReadChunkQuestionsRepository]) -> Located | Missing:
    """The project of the question ``{question_id}`` names — its chunk's."""
    question = questions.get_question(question_id)
    not_found = partial(problems.question_not_found_problem, question_id)
    if question is None or question.project_id is None:
        return Missing(not_found)
    return Located(question.project_id, not_found)


@inject_sync
def of_decision(decision_id: str, decisions: FromDishka[IReadChunkDecisionsRepository]) -> Located | Missing:
    """The project of the decision ``{decision_id}`` names — its chunk's."""
    decision = decisions.get_decision(decision_id)
    not_found = partial(problems_chunks.decision_not_found_problem, f"unknown decision {decision_id}")
    if decision is None or decision.project_id is None:
        return Missing(not_found)
    return Located(decision.project_id, not_found)


@inject_sync
def of_chunk_submission(chunk_id: str, records: FromDishka[IReadChunkRecordRepository]) -> Located | Missing:
    """The project of the chunk ``{chunk_id}`` names, a hidden one answering as an unknown submission of it."""
    chunk = records.get(chunk_id)
    not_found = partial(problems_chunks.submission_not_found_problem, "unknown submission")
    if chunk is None or chunk.project_id is None:
        return Missing(not_found)
    return Located(chunk.project_id, not_found)


@inject_sync
def of_run(chunk_id: str, records: FromDishka[IReadChunkRecordRepository]) -> Located | Missing:
    """The project of the routine run ``{chunk_id}`` names — a hidden one answering as an unknown run."""
    chunk = records.get(chunk_id)
    not_found = partial(problems_garden.run_not_found_problem, f"unknown run {chunk_id}")
    if chunk is None or chunk.project_id is None:
        return Missing(not_found)
    return Located(chunk.project_id, not_found)
