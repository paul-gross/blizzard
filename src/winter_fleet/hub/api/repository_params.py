"""The repository a call names.

A repository a call names — a path segment — is its id or its slug, resolved here to the repository within the call's
tenant; nothing past the edge holds a slug. A slug the repository left still resolves to it, served without a
redirect; a display name never resolves. An unresolved repository answers ``404``."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends

from winter_fleet.hub.api import problems_admin
from winter_fleet.hub.api.access import RequestAccess
from winter_fleet.hub.api.auth_session import RequestTenant
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_params import PathProject
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, IReadRepositoryRecordRepository
from winter_fleet.hub.domain.projects.links import IReadProjectLinks


@inject_sync
def path_repository(
    repository: str,
    _tenant: RequestTenant,
    repositories: FromDishka[IReadRepositoryRecordRepository],
) -> ConfiguredRepository:
    """The repository the ``{repository}`` path segment names, by id, slug or former slug; ``404`` when none."""
    found = repositories.resolve(repository)
    if found is None:
        raise _not_found(repository)
    return found


def _not_found(value: str) -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems_admin.repository_not_found_problem, f"unknown repository {value!r}"))


PathRepository = Annotated[ConfiguredRepository, Depends(path_repository)]


@inject_sync
def linked_repository(
    repository: str,
    project: PathProject,
    record: PathRepository,
    links: FromDishka[IReadProjectLinks],
    access: RequestAccess,
    reads: Viewed,
) -> ConfiguredRepository:
    """The repository a write to one of the project's links names. One the project does not link, and no project the
    caller views links either, answers ``404`` as a missing one does."""
    link = links.repository_link(project.project_id, record.repository_id)
    return record if link is not None and link.linked else viewed_repository(repository, access, reads)


LinkedRepository = Annotated[ConfiguredRepository, Depends(linked_repository)]


def viewed_repository(repository: str, access: RequestAccess, reads: Viewed) -> ConfiguredRepository:
    """The repository a view's ``{repository}`` names, among those a project the caller views links; ``404`` when it
    names none of them."""
    found = reads.repositories.resolve(repository)
    if found is None:
        refusal = _not_found(repository)
        raise access.refusing(refusal) if reads.repositories.hides(repository) else refusal
    return found


ViewedRepository = Annotated[ConfiguredRepository, Depends(viewed_repository)]
