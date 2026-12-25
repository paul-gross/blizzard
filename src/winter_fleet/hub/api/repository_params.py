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
from winter_fleet.hub.api.auth_session import RequestTenant
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, IReadRepositoryRecordRepository


@inject_sync
def path_repository(
    repository: str,
    _tenant: RequestTenant,
    repositories: FromDishka[IReadRepositoryRecordRepository],
) -> ConfiguredRepository:
    """The repository the ``{repository}`` path segment names, by id, slug or former slug; ``404`` when none."""
    return _found(repository, repositories.resolve(repository))


def _found(value: str, repository: ConfiguredRepository | None) -> ConfiguredRepository:
    if repository is None:
        raise ProblemHTTPException(
            partial(problems_admin.repository_not_found_problem, f"unknown repository {value!r}")
        )
    return repository


PathRepository = Annotated[ConfiguredRepository, Depends(path_repository)]


def viewed_repository(repository: str, reads: Viewed) -> ConfiguredRepository:
    """The repository a view's ``{repository}`` names, among those a project the caller views links; ``404`` when it
    names none of them."""
    return _found(repository, reads.repositories.resolve(repository))


ViewedRepository = Annotated[ConfiguredRepository, Depends(viewed_repository)]
