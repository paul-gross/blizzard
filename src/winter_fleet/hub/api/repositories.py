"""Repository routes — the configured-record verbs (create, list, show, patch, retire,
enable). Writes go only through
``ConfigAuthoring``; the actor and door come from the request's :class:`ChangeContext`.
The records are inert."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.access import anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.credential_choice import credential_choice
from winter_fleet.hub.api.door import RequestDoor, change_context
from winter_fleet.hub.api.forge_choice import forge_choice
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.record_reads import Reads, RecordReads
from winter_fleet.hub.api.repository_params import PathRepository, ViewedRepository
from winter_fleet.hub.api.user_names import user_names
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.credential_naming import CREDENTIAL_FIELD
from winter_fleet.hub.domain.config.credentials import ConfiguredCredential
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.config.forge_resolution import FORGE_FIELD
from winter_fleet.hub.domain.config.forges import ConfiguredForge
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    RepositoryCoordinateTaken,
    RepositoryDraft,
    RepositoryEdit,
    RepositorySlugTaken,
)
from winter_fleet.hub.scopes.narrowed import NarrowedReads
from winter_fleet.wire.repository import (
    RepositoriesListView,
    RepositoryCreateRequest,
    RepositoryPatchRequest,
    RepositorySummary,
)

router = APIRouter(
    prefix="/api", tags=["repositories"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)
#: The tenant's config writer, resolved through the request's scope.
Authoring = FromDishka[ConfigAuthoring]


def _summary(
    record: ConfiguredRepository,
    forge: ConfiguredForge | None,
    credential: ConfiguredCredential | None,
    names: Mapping[str, str],
) -> RepositorySummary:
    """``record``'s summary. Its forge and credential are ``None`` to a caller without the tenant-wide view, whose
    fields then read empty rather than ``null``: a released client reads each as a string."""
    fields = record.fields
    return RepositorySummary(
        repository_id=record.repository_id,
        slug=record.slug,
        name=record.name,
        forge_id="" if forge is None else forge.forge_id,
        forge_slug="" if forge is None else forge.slug,
        forge_name="" if forge is None else forge.name,
        owner=fields.owner,
        repo=fields.repo,
        base_branch=fields.base_branch,
        landing_policy=fields.landing_policy,
        history=fields.history,
        allow_no_ci=fields.allow_no_ci,
        no_ci_grace_seconds=fields.no_ci_grace_seconds,
        park_timeout_hours=fields.park_timeout_hours,
        revision=record.revision,
        created_at=iso_utc(record.created_at),
        created_by=record.created_by,
        created_by_name=names.get(record.created_by),
        retired=record.retired,
        credential_id="" if credential is None else credential.credential_id,
        credential_slug="" if credential is None else credential.slug,
        credential_name="" if credential is None else credential.name,
    )


def _viewed(
    records: list[ConfiguredRepository], reads: NarrowedReads, users: IReadUserRepository
) -> list[RepositorySummary]:
    """``records``' summaries as the caller ``reads`` was opened for sees them."""
    names = user_names(users, (r.created_by for r in records))
    forges = reads.forges.get_many(list({r.fields.forge_id for r in records}))
    credentials = reads.credentials.get_many(list({r.fields.credential_id for r in records}))
    return [_summary(r, forges.get(r.fields.forge_id), credentials.get(r.fields.credential_id), names) for r in records]


def _shown(record: ConfiguredRepository, reads: RecordReads) -> RepositorySummary:
    """``record``'s summary, with the forge and credential it names."""
    forge = reads.forges.get(record.fields.forge_id)
    assert forge is not None
    credential = reads.credentials.get(record.fields.credential_id)
    assert credential is not None
    return _summary(record, forge, credential, user_names(reads.users, [record.created_by]))


def _unprocessable(exc: ConfigFieldError) -> ProblemHTTPException:
    return ProblemHTTPException(
        partial(problems_admin.config_field_invalid_problem, "body", exc.field, exc.message, exc.code)
    )


def _conflict(exc: Exception) -> ProblemHTTPException:
    if isinstance(exc, RepositorySlugTaken):
        return ProblemHTTPException(partial(problems_admin.repository_slug_taken_problem, str(exc)))
    if isinstance(exc, RepositoryCoordinateTaken):
        return ProblemHTTPException(partial(problems_admin.repository_coordinate_taken_problem, str(exc)))
    return ProblemHTTPException(partial(problems.revision_conflict_problem, str(exc)))


@router.get(
    "/repositories",
    response_model=RepositoriesListView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def list_repositories(
    reads: Viewed, users: FromDishka[IReadUserRepository], include_retired: bool = False
) -> RepositoriesListView:
    """Every stored repository by slug, retired ones hidden unless `include_retired`. A caller who views only some
    projects gets the repositories those link, each with its forge's and credential's fields empty."""
    records = reads.repositories.list_all(include_retired=include_retired)
    return RepositoriesListView(repositories=_viewed(records, reads, users))


@router.post("/repositories", response_model=RepositorySummary, status_code=status.HTTP_201_CREATED)
@inject_sync
def create_repository(
    request: RepositoryCreateRequest,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CONFIG_EDIT))],
    door: RequestDoor,
    authoring: Authoring,
    reads: Reads,
) -> RepositorySummary:
    """Store a new repository at revision 1 on the forge `forge` names, acting with the credential `credential` names;
    its `name` is its `slug` when omitted. 422 naming the field for a malformed `slug` or `name`, a blank field, or a
    credential whose secret is missing or retired, with the code `forge_required` for no `forge`, `forge_unavailable`
    for an unknown or retired forge, and `field_moved_to_forge` for a `forge_api_url`, which the forge carries —
    naming that forge where one can be told; 409 for a slug some repository holds or a taken `(forge, owner, repo)`,
    naming the holder.

    422 on `credential` for a body naming none, and coded `credential_unavailable` for an unknown or retired
    credential, `credential_forge_mismatch` for one of another forge, and `forge_capability_missing` for a landing
    policy the credential cannot honour; 422 `field_moved_to_credential` for a `secret_name`, which the credential
    carries, whether or not `credential` is sent beside it."""
    draft = RepositoryDraft(
        owner=request.owner,
        repo=request.repo,
        base_branch=request.base_branch,
        landing_policy=request.landing_policy,
        history=request.history,
        allow_no_ci=request.allow_no_ci,
        park_timeout_hours=request.park_timeout_hours,
        no_ci_grace_seconds=request.no_ci_grace_seconds,
    )
    try:
        created = authoring.create_repository_naming(
            request.slug,
            request.name,
            draft,
            forge_choice(request, reads.forges),
            change_context(identity, door),
            credential=credential_choice(request, reads.credentials),
        )
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except (RepositorySlugTaken, RepositoryCoordinateTaken) as exc:
        raise _conflict(exc) from exc
    return _shown(created, reads)


@router.get(
    "/repositories/{repository}",
    response_model=RepositorySummary,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def get_repository(
    repository: ViewedRepository, reads: Viewed, users: FromDishka[IReadUserRepository]
) -> RepositorySummary:
    """One repository by id or slug — a slug it left included — retired or not. 404 on an unknown repository, and on
    one no project the caller views links."""
    (summary,) = _viewed([repository], reads, users)
    return summary


@router.patch("/repositories/{repository}", response_model=RepositorySummary)
@inject_sync
def patch_repository(
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CONFIG_EDIT))],
    record: PathRepository,
    request: RepositoryPatchRequest,
    door: RequestDoor,
    authoring: Authoring,
    reads: Reads,
    if_match: Annotated[int | None, Header()] = None,
) -> RepositorySummary:
    """Apply only the fields present. An explicit `null` clears `park_timeout_hours` or `no_ci_grace_seconds` and is
    refused on any other field. A patch that changes nothing writes nothing. 404 unknown; 409 for a stale `If-Match`,
    or a slug or `(forge, owner, repo)` already taken; 422 names the field, coded as on create. Moving the forge needs a
    `credential` on the new forge, else 422 `credential_forge_mismatch`."""
    present = request.model_fields_set
    stated = {field: getattr(request, field) for field in present if field not in (FORGE_FIELD, CREDENTIAL_FIELD)}
    edit = RepositoryEdit(**stated)
    try:
        edited = authoring.edit_repository_naming(
            record,
            edit,
            forge_choice(request, reads.forges),
            change_context(identity, door),
            if_match=if_match,
            credential=credential_choice(request, reads.credentials),
        )
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except (ConfigRevisionConflict, RepositoryCoordinateTaken, RepositorySlugTaken) as exc:
        raise _conflict(exc) from exc
    return _shown(edited, reads)


@router.post("/repositories/{repository}/retire", response_model=RepositorySummary)
@inject_sync
def retire_repository(
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CONFIG_EDIT))],
    record: PathRepository,
    door: RequestDoor,
    authoring: Authoring,
    reads: Reads,
    if_match: Annotated[int | None, Header()] = None,
) -> RepositorySummary:
    """Retire a repository — a reversible brake that keeps its coordinate claim. Retiring a
    retired repository changes nothing. 404 unknown, 409 for a stale `If-Match`."""
    try:
        retired = authoring.retire_repository(record, change_context(identity, door), if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _conflict(exc) from exc
    return _shown(retired, reads)


@router.post("/repositories/{repository}/enable", response_model=RepositorySummary)
@inject_sync
def enable_repository(
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CONFIG_EDIT))],
    record: PathRepository,
    door: RequestDoor,
    authoring: Authoring,
    reads: Reads,
    if_match: Annotated[int | None, Header()] = None,
) -> RepositorySummary:
    """Re-enable a retired repository; enabling an active one changes nothing. 404 unknown,
    409 for a stale `If-Match`, 422 when its credential's secret has since been retired."""
    try:
        enabled = authoring.enable_repository(record, change_context(identity, door), if_match=if_match)
    except ConfigFieldError as exc:
        raise _unprocessable(exc) from exc
    except ConfigRevisionConflict as exc:
        raise _conflict(exc) from exc
    return _shown(enabled, reads)
