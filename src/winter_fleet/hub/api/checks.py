"""Setup checks: the same local collection verbs on three different owner paths."""

from collections.abc import Callable
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.check_definitions import CheckField
from winter_fleet.hub.api.access import Locator, anywhere, gate, project_path
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.door import RequestDoor, change_context
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.problem_rendering import declared_problem_response
from winter_fleet.hub.api.project_params import PathProject, ViewedProject
from winter_fleet.hub.api.repository_params import LinkedRepository, PathRepository, ViewedRepository
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import TENANT, Tenant
from winter_fleet.hub.domain.config.changes import ChangeContext
from winter_fleet.hub.domain.config.check_definitions import (
    CheckAuthoring,
    CheckEdit,
    CheckExists,
    CheckNotFound,
    CheckOwner,
    Definition,
    InvalidCheck,
    StaleChecks,
)
from winter_fleet.wire import check_definitions as wire

router = APIRouter(
    prefix="/api", tags=["checks"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)
Revision = Annotated[str, Header(alias="If-Match", pattern=r"^[0-9]+$", max_length=20)]
Writer = FromDishka[CheckAuthoring]


def _repository(repository: PathRepository) -> CheckOwner:
    return CheckOwner(repository_id=repository.repository_id)


def _workspace(project: PathProject) -> CheckOwner:
    return CheckOwner(project_id=project.project_id)


def _link(project: PathProject, repository: LinkedRepository) -> CheckOwner:
    return CheckOwner(project.project_id, repository.repository_id)


def _viewed_repository(repository: ViewedRepository) -> CheckOwner:
    return CheckOwner(repository_id=repository.repository_id)


def _viewed_workspace(project: ViewedProject) -> CheckOwner:
    return CheckOwner(project_id=project.project_id)


def _viewed_link(project: ViewedProject, repository: ViewedRepository) -> CheckOwner:
    return CheckOwner(project.project_id, repository.repository_id)


def _missing(*, instance: str) -> wire.CheckNotFoundProblem:
    return wire.CheckNotFoundProblem(
        type=wire.CHECK_NOT_FOUND,
        title="Check not found",
        status=404,
        detail="Unknown active owner or local check",
        instance=instance,
    )


def _invalid(field: CheckField, *, instance: str) -> wire.InvalidCheckProblem:
    return wire.InvalidCheckProblem(
        type=wire.INVALID_CHECK,
        title="Invalid check",
        status=422,
        detail=f"Invalid check {field}",
        instance=instance,
        field=field,
    )


def _duplicate(*, instance: str) -> wire.CheckExistsProblem:
    return wire.CheckExistsProblem(
        type=wire.CHECK_EXISTS,
        title="Check exists",
        status=409,
        detail="This slug already has a local definition",
        instance=instance,
        field="slug",
    )


def _stale(revision: int, *, instance: str) -> wire.StaleChecksProblem:
    return wire.StaleChecksProblem(
        type=wire.STALE_CHECKS,
        title="Stale checks",
        status=409,
        detail="Reload the check collection before editing",
        instance=instance,
        revision=revision,
    )


def check_validation_response(request: Request, exc: RequestValidationError) -> JSONResponse | None:
    """Name invalid fields without reflecting command input. Leave JSON syntax errors to FastAPI."""
    error = exc.errors()[0]
    if error["type"] == "json_invalid":
        return None
    loc = error["loc"]
    field: CheckField = "command"
    if loc[0] == "header":
        field = "If-Match"
    elif loc[-1] == "slug":
        field = "slug"
    elif loc[-1] == "policy":
        field = "policy"
    return declared_problem_response(request, _invalid(field, instance=request.url.path))


def _edit(
    authoring: CheckAuthoring,
    owner: CheckOwner,
    revision: str,
    ctx: ChangeContext,
    *,
    slug: str | None = None,
    body: wire.CheckDefinitionRequest | None = None,
) -> wire.CheckCollection:
    try:
        definition = Definition(body.slug, body.command, body.policy) if body else None
        edit = CheckEdit(int(revision), slug, definition)
        current = authoring.edit(owner, edit, ctx)
    except CheckNotFound as exc:
        raise ProblemHTTPException(_missing) from exc
    except InvalidCheck as exc:
        raise ProblemHTTPException(partial(_invalid, exc.field)) from exc
    except CheckExists as exc:
        raise ProblemHTTPException(_duplicate) from exc
    except StaleChecks as exc:
        raise ProblemHTTPException(partial(_stale, exc.revision)) from exc
    return wire.CheckCollection.model_validate(current, from_attributes=True)


def _routes(
    path: str,
    scope: str,
    resolve: Callable[..., CheckOwner],
    viewed: Callable[..., CheckOwner],
    verb: Permission,
    at: Tenant | Locator,
) -> None:
    """The collection verbs on one owner path, each write gated in the area ``at`` names: a repository's checks at the
    tenant, a workspace's or a link's in its project. A repository's checks read wherever the repository does. A view
    names its owner through ``viewed``, a write through ``resolve``."""
    view_at = anywhere if isinstance(at, Tenant) else at

    @router.get(path, name=f"get_{scope}_checks", dependencies=[Depends(gate(Permission.FLEET_VIEW, at=view_at))])
    def get_checks(owner: Annotated[CheckOwner, Depends(viewed)], reads: Viewed) -> wire.CheckCollection:
        try:
            return wire.CheckCollection.model_validate(reads.checks.get(owner), from_attributes=True)
        except CheckNotFound as exc:
            raise ProblemHTTPException(_missing) from exc

    @router.post(path, name=f"create_{scope}_check", status_code=201)
    @inject_sync
    def create_check(
        identity: Annotated[ResolvedIdentity, Depends(gate(verb, at=at))],
        door: RequestDoor,
        owner: Annotated[CheckOwner, Depends(resolve)],
        body: wire.CheckDefinitionRequest,
        if_match: Revision,
        writer: Writer,
    ) -> wire.CheckCollection:
        return _edit(writer, owner, if_match, change_context(identity, door), body=body)

    @router.put(path + "/{slug}", name=f"replace_{scope}_check")
    @inject_sync
    def replace_check(
        identity: Annotated[ResolvedIdentity, Depends(gate(verb, at=at))],
        door: RequestDoor,
        owner: Annotated[CheckOwner, Depends(resolve)],
        slug: str,
        body: wire.CheckDefinitionRequest,
        if_match: Revision,
        writer: Writer,
    ) -> wire.CheckCollection:
        return _edit(writer, owner, if_match, change_context(identity, door), slug=slug, body=body)

    @router.delete(path + "/{slug}", name=f"delete_{scope}_check")
    @inject_sync
    def delete_check(
        identity: Annotated[ResolvedIdentity, Depends(gate(verb, at=at))],
        door: RequestDoor,
        owner: Annotated[CheckOwner, Depends(resolve)],
        slug: str,
        if_match: Revision,
        writer: Writer,
    ) -> wire.CheckCollection:
        return _edit(writer, owner, if_match, change_context(identity, door), slug=slug)


_routes(
    "/repositories/{repository}/checks", "repository", _repository, _viewed_repository, Permission.CONFIG_EDIT, TENANT
)
_routes(
    "/projects/{project}/checks",
    "workspace",
    _workspace,
    _viewed_workspace,
    Permission.PROJECT_EDIT,
    project_path,
)
_routes(
    "/projects/{project}/repository-links/{repository}/checks",
    "link",
    _link,
    _viewed_link,
    Permission.LINK_EDIT,
    project_path,
)
