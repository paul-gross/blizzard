"""The project a call acts in, and the project a call names.

A call that needs a project — a create, or a lookup by a scope slug or a routine name — and names
none acts in the tenant's project when the tenant holds exactly one. Otherwise it is refused
``422 project_required``, its body listing the tenant's projects so the caller can name one. A
listing that names no project needs none: it reads the whole tenant.

A project a call names — a path segment, ``?project=``, a body field — is its id or its slug,
resolved here to the project within the call's tenant; nothing past the edge holds a slug. A slug
the project left still resolves to it, served without a redirect; a display name never resolves.
An unresolved project answers ``404`` on a path and ``422`` in a query or a body."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

from winter_fleet.auth_core import Permission
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.access import Access, RequestAccess
from winter_fleet.hub.api.auth_session import RequestTenant
from winter_fleet.hub.api.narrowed import TranscriptsRead, Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.problem_rendering import declared_problem_response
from winter_fleet.hub.auth.reach import Project as ProjectArea
from winter_fleet.hub.domain.projects.model import (
    IReadProjectRepository,
    Project,
    ProjectId,
    ProjectRequired,
    sole_project,
)
from winter_fleet.hub.scopes.narrowed import NarrowedReads
from winter_fleet.wire.project import ProjectRef, ProjectRequiredBody

PROJECT_REQUIRED = "project_required"
#: The validation ``type`` of a ``422`` naming a project the tenant does not hold.
UNKNOWN_PROJECT = "unknown_project"


def project_of_call(projects: IReadProjectRepository, access: Access) -> Project:
    """The project a call naming none acts in — the only one its caller sees; :class:`ProjectRequired`, listing those
    they see, otherwise, so a project hidden from them changes neither answer. For an edge that needs a project only
    for part of what it was sent."""
    return sole_project([project for project in projects.list_all() if access.sees(project.project_id)])


@inject_sync
def call_project(access: RequestAccess, projects: FromDishka[IReadProjectRepository]) -> Project:
    """The project of a call that needs one (:func:`project_of_call`), as a dependency."""
    return project_of_call(projects, access)


CallProject = Annotated[Project, Depends(call_project)]


def _unknown(value: str) -> str:
    return f"unknown project {value!r}"


def _unprocessable(where: str, field: str, value: str) -> HTTPException:
    if (where, field) == ("query", "project"):
        return ProblemHTTPException(partial(problems.unknown_query_project_problem, value))
    return ProblemHTTPException(partial(problems_admin.unknown_body_project_problem, field, value))


@inject_sync
def path_project(project: str, _tenant: RequestTenant, projects: FromDishka[IReadProjectRepository]) -> Project:
    """The project the ``{project}`` path segment names, by id, slug or former slug; ``404`` when it names none."""
    found = projects.resolve(project)
    if found is None:
        raise ProblemHTTPException(partial(problems_admin.project_not_found_problem, _unknown(project)))
    return found


PathProject = Annotated[Project, Depends(path_project)]


def viewed_project(project: str, reads: Viewed) -> Project:
    """The project a view's ``{project}`` names, by id, slug or former slug, among those the caller views; ``404``
    when it names none of them."""
    found = reads.projects.resolve(project)
    if found is None:
        raise ProblemHTTPException(partial(problems_admin.project_not_found_problem, _unknown(project)))
    return found


ViewedProject = Annotated[Project, Depends(viewed_project)]


def _query_project(projects: IReadProjectRepository, project: str | None, access: Access | None) -> ProjectId | None:
    if project is None:
        return None
    return _named_project(projects, project, ("query", "project"), access).project_id


def _named_project(
    projects: IReadProjectRepository, value: str, where: tuple[str, str], access: Access | None
) -> Project:
    found = projects.resolve(value)
    if found is None:
        raise _unprocessable(*where, value)
    if access is not None and not access.sees(found.project_id):
        raise access.refusing(_unprocessable(*where, value))
    return found


@inject_sync
def query_project(
    access: RequestAccess, projects: FromDishka[IReadProjectRepository], project: str | None = None
) -> ProjectId | None:
    """The project ``?project=`` narrows a person's read to — ``None`` when the query names none, so the read takes
    every project the caller reads; ``422`` when it names a project the tenant does not hold, or one the caller does
    not see, so the two answer alike."""
    return _query_project(projects, project, access)


@inject_sync
def tenant_query_project(
    _tenant: RequestTenant, projects: FromDishka[IReadProjectRepository], project: str | None = None
) -> ProjectId | None:
    """The project ``?project=`` narrows a machine credential's read to, among every project of its tenant."""
    return _query_project(projects, project, None)


#: ``?project=`` on a runner route, which every project of the runner's tenant answers.
TenantQueryProject = Annotated[ProjectId | None, Depends(tenant_query_project)]
QueryProject = Annotated[ProjectId | None, Depends(query_project)]


def viewed_query_project(access: RequestAccess, reads: Viewed, project: str | None = None) -> ProjectId | None:
    """The project ``?project=`` narrows a view to, among those the caller views — ``None`` when the query names none;
    ``422`` when it names no project, or one the caller does not see, so the two answer alike; ``403`` when it names
    one they see but do not view."""
    return _narrowed_query_project(Permission.FLEET_VIEW, access, reads, project)


ViewedQueryProject = Annotated[ProjectId | None, Depends(viewed_query_project)]


def transcripts_query_project(
    access: RequestAccess, reads: TranscriptsRead, project: str | None = None
) -> ProjectId | None:
    """:func:`viewed_query_project` for a read of transcripts, among the projects the caller reads them in."""
    return _narrowed_query_project(Permission.TRANSCRIPT_READ, access, reads, project)


TranscriptsQueryProject = Annotated[ProjectId | None, Depends(transcripts_query_project)]


def _narrowed_query_project(
    verb: Permission, access: Access, reads: NarrowedReads, project: str | None
) -> ProjectId | None:
    """The project ``project`` names among those ``reads``, opened for ``verb``, covers."""
    if project is None:
        return None
    found = reads.projects.resolve(project)
    if found is not None:
        return found.project_id
    hidden = reads.projects.hidden(project)
    if hidden is not None:
        unknown = partial(problems.unknown_query_project_problem, project)
        access.require(verb, ProjectArea(hidden), not_found=unknown)
    raise _unprocessable("query", "project", project)


def viewed_project_of_call(reads: NarrowedReads) -> Project:
    """The project a view naming none reads — the only one its caller views; :class:`ProjectRequired`, listing those
    they view, otherwise. For a view that needs a project only for part of what it was asked."""
    return sole_project(reads.projects.list_all())


def viewed_call_project(reads: Viewed) -> Project:
    """The project of a view that needs one (:func:`viewed_project_of_call`), as a dependency."""
    return viewed_project_of_call(reads)


ViewedCallProject = Annotated[Project, Depends(viewed_call_project)]


def body_project(
    value: str, projects: IReadProjectRepository, *, field: str = "project", access: Access | None = None
) -> Project:
    """The project a body's ``field`` names, by id, slug or former slug; ``422`` naming the field when it names
    none, or, given the caller's ``access``, one they do not see."""
    return _named_project(projects, value, ("body", field), access)


def project_ref(project: Project) -> ProjectRef:
    """``project`` as a refusal names it."""
    return ProjectRef(project_id=project.project_id, slug=project.slug, name=project.name)


def refuse_project_required(request: Request, exc: Exception) -> JSONResponse:
    """Answer a call that needs a project and named none while its tenant does not hold exactly one: ``422`` with
    the code ``project_required`` and the tenant's projects."""
    assert isinstance(exc, ProjectRequired)
    declared = declared_problem_response(request, problems.project_required_problem(exc, instance=request.url.path))
    if declared is not None:
        return declared
    body = ProjectRequiredBody(message=str(exc), projects=[project_ref(project) for project in exc.projects])
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": body.model_dump()})
