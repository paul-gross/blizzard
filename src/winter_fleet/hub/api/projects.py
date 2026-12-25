"""Project routes — the configured-record verbs a project takes (create, list, show, patch; a project is never retired),
and a project's source and repository links (list, link, retire to unlink). Writes go only through ``ProjectAuthoring``;
the actor and door come from the request's :class:`ChangeContext`.

``{project}`` is the project's id or slug, a slug it left among them (:func:`path_project`). The built-in ``hub``
source is linked to every project without a stored link: a listing reports it, linking it changes nothing, and
unlinking it is refused ``409``, as is any write on it."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Header, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.access import RequestAccess, anywhere, gate, project_path
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.door import RequestDoor, change_context
from winter_fleet.hub.api.locators import in_projects
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_params import PathProject
from winter_fleet.hub.api.repository_params import PathRepository
from winter_fleet.hub.api.work_source_params import configurable_work_source, resolved_work_source
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.domain.config.check_definitions import IReadCheckRepository
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.config.landing_policies import landing_sort_key
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, IReadRepositoryRecordRepository
from winter_fleet.hub.domain.config.work_sources import ConfiguredWorkSource, IReadWorkSourceRepository, is_built_in
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits, ReadTransaction
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
from winter_fleet.hub.domain.projects.links import (
    BuiltInSourceLink,
    IReadProjectLinks,
    RepositoryLink,
    SourceLink,
    built_in_source_link,
)
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectEdit, ProjectSlugTaken
from winter_fleet.hub.domain.projects.order import LandingOrderConflict, RepositoryNotLinked
from winter_fleet.wire.project import (
    LandingOrderRequest,
    LandingPositionRequest,
    ProjectCreateRequest,
    ProjectPatchRequest,
    ProjectsListView,
    ProjectView,
    RepositoryLinkPatchRequest,
    RepositoryLinksView,
    RepositoryLinkView,
    SourceLinksView,
    SourceLinkView,
)

router = APIRouter(
    prefix="/api", tags=["projects"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)

_VIEW_PROJECT = Depends(gate(Permission.FLEET_VIEW, at=project_path))
ProjectCreator = Annotated[ResolvedIdentity, Depends(gate(Permission.PROJECT_EDIT))]
ProjectEditor = Annotated[ResolvedIdentity, Depends(gate(Permission.PROJECT_EDIT, at=project_path))]
#: Linking a source or repository is a tenant act, refused before the name it links is read.
Linker = Annotated[ResolvedIdentity, Depends(gate(Permission.LINK_EDIT))]
LinkEditor = Annotated[ResolvedIdentity, Depends(gate(Permission.LINK_EDIT, at=project_path))]
IfMatch = Annotated[int | None, Header()]
Authoring = FromDishka[ProjectAuthoring]
ProjectReads = FromDishka[IReadProjectRepository]
LinkReads = FromDishka[IReadProjectLinks]
RepositoryReads = FromDishka[IReadRepositoryRecordRepository]
WorkSourceReads = FromDishka[IReadWorkSourceRepository]


def _view(record: Project) -> ProjectView:
    return ProjectView(
        project_id=record.project_id,
        slug=record.slug,
        name=record.name,
        description=record.description,
        color=record.color,
        revision=record.revision,
        created_at=iso_utc(record.created_at),
    )


def _source_view(link: SourceLink, source: ConfiguredWorkSource | None) -> SourceLinkView:
    return SourceLinkView(
        project_id=link.project_id,
        name=link.work_source_id,
        slug=source.slug if source is not None else None,
        linked=link.linked,
        revision=link.revision,
    )


def _built_in_view(link: BuiltInSourceLink) -> SourceLinkView:
    return SourceLinkView(
        project_id=link.project_id,
        name=link.work_source_id,
        slug=link.work_source_id,
        linked=link.linked,
        built_in=True,
    )


def _check_names(
    project: Project, checks: IReadCheckRepository, *, transaction: ReadTransaction | None = None
) -> dict[str, list[str]]:
    """One project snapshot, not a separate command read per repository card."""
    return {
        repo.repository_id: [check.slug for check in repo.checks]
        for repo in checks.for_project(project.project_id, transaction).repositories
    }


def _repository_view(
    link: RepositoryLink, repository: ConfiguredRepository, names: dict[str, list[str]]
) -> RepositoryLinkView:
    return RepositoryLinkView(
        project_id=link.project_id,
        repository_id=link.repository_id,
        slug=repository.slug,
        name=repository.name,
        linked=link.linked,
        revision=link.revision,
        position=link.position,
        base_branch=link.base_branch,
        effective_base_branch=link.effective_base_branch(repository),
        check_slugs=names.get(link.repository_id, []),
    )


def _unprocessable(field: str, message: str, kind: str = "value_error", where: str = "body") -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems_admin.config_field_invalid_problem, where, field, message, kind))


def _conflict(exc: Exception) -> ProblemHTTPException:
    if isinstance(exc, ProjectSlugTaken):
        return ProblemHTTPException(partial(problems_admin.project_slug_taken_problem, str(exc)))
    return ProblemHTTPException(partial(problems.revision_conflict_problem, str(exc)))


def _landing_order_conflict(exc: LandingOrderConflict) -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems_admin.landing_order_conflict_problem, f"{exc}; run it again"))


def _not_found(detail: str) -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems_admin.project_link_not_found_problem, detail))


def _edit(request: ProjectPatchRequest) -> ProjectEdit:
    """The sparse edit ``request`` states; ``422`` naming a field it sets to ``null``."""
    present = {field: getattr(request, field) for field in request.model_fields_set}
    for field, value in present.items():
        if value is None:
            raise _unprocessable(field, "may not be null")
    return ProjectEdit(**{field: present.get(field, UNSET) for field in ("slug", "name", "description", "color")})


# --- Projects ----------------------------------------------------------------------------------------------------


@router.get(
    "/projects", response_model=ProjectsListView, dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))]
)
@inject_sync
def list_projects(projects: ProjectReads, access: RequestAccess) -> ProjectsListView:
    """Every project of the tenant the caller views, by slug."""
    viewable = access.where(Permission.FLEET_VIEW)
    return ProjectsListView(
        projects=[_view(record) for record in projects.list_all() if in_projects(viewable, record.project_id)]
    )


@router.post("/projects", response_model=ProjectView, status_code=status.HTTP_201_CREATED)
@inject_sync
def create_project(
    identity: ProjectCreator, request: ProjectCreateRequest, door: RequestDoor, authoring: Authoring
) -> ProjectView:
    """Store a new project at revision 1, serving no source or repository but the built-in ``hub`` source until it is
    linked. With no ``color``, it takes the tenant's least-used one. 422 naming the field for a malformed slug, a blank
    or padded name or a color that is neither a palette name nor a #rrggbb; 409 when the slug is another project's
    current slug."""
    try:
        record = authoring.create(
            request.slug,
            request.name,
            change_context(identity, door),
            description=request.description,
            color=request.color,
        )
    except ConfigFieldError as exc:
        raise _unprocessable(exc.field, exc.message) from exc
    except ProjectSlugTaken as exc:
        raise _conflict(exc) from exc
    return _view(record)


@router.get("/projects/{project}", response_model=ProjectView, dependencies=[_VIEW_PROJECT])
@inject_sync
def get_project(project: PathProject) -> ProjectView:
    """One project, named by its id, its slug, or a slug it left. 404 when it names none."""
    return _view(project)


@router.patch("/projects/{project}", response_model=ProjectView)
@inject_sync
def patch_project(
    identity: ProjectEditor,
    project: PathProject,
    request: ProjectPatchRequest,
    door: RequestDoor,
    authoring: Authoring,
    if_match: IfMatch = None,
) -> ProjectView:
    """Apply only the fields present; an explicit `null` is refused naming the field. A patch that changes nothing
    writes nothing. A slug the project leaves keeps naming it until another project takes it. 404 unknown; 409 for a
    stale `If-Match` (naming the current revision) or a slug another project holds; 422 naming the field."""
    edit = _edit(request)
    try:
        edited = authoring.edit(project, edit, change_context(identity, door), if_match=if_match)
    except ConfigFieldError as exc:
        raise _unprocessable(exc.field, exc.message) from exc
    except (ConfigRevisionConflict, ProjectSlugTaken) as exc:
        raise _conflict(exc) from exc
    return _view(edited)


# --- Source links ------------------------------------------------------------------------------------------------


@router.get("/projects/{project}/source-links", response_model=SourceLinksView, dependencies=[_VIEW_PROJECT])
@inject_sync
def list_source_links(project: PathProject, links: LinkReads, work_sources: WorkSourceReads) -> SourceLinksView:
    """The project's standing source links by source id, each with the source's current slug, the built-in ``hub``
    source among them. 404 when the project is unknown."""
    standing = links.sources_of(project.project_id)
    held = work_sources.get_many([link.work_source_id for link in standing])
    views = [_source_view(link, held.get(link.work_source_id)) for link in standing]
    views.append(_built_in_view(built_in_source_link(project)))
    return SourceLinksView(source_links=sorted(views, key=lambda view: view.slug or view.name))


@router.put("/projects/{project}/source-links/{source}", response_model=SourceLinkView)
@inject_sync
def link_source(
    identity: Linker,
    project: PathProject,
    source: str,
    door: RequestDoor,
    authoring: Authoring,
    work_sources: WorkSourceReads,
    if_match: IfMatch = None,
) -> SourceLinkView:
    """Link the project to a stored work source, named by its id or slug (a slug it left included), retired or not —
    a first link, or a relink of one it unlinked; a standing link, and the built-in ``hub`` source, are left as they
    are. 404 for an unknown project or source; 409 for a stale `If-Match` on a stored link."""
    if is_built_in(source):
        return _built_in_view(built_in_source_link(project))
    record = resolved_work_source(source, work_sources)
    try:
        link = authoring.link_source(project, record, change_context(identity, door), if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _conflict(exc) from exc
    return _source_view(link, record)


@router.post("/projects/{project}/source-links/{source}/retire", response_model=SourceLinkView)
@inject_sync
def unlink_source(
    identity: LinkEditor,
    project: PathProject,
    source: str,
    door: RequestDoor,
    authoring: Authoring,
    links: LinkReads,
    work_sources: WorkSourceReads,
    if_match: IfMatch = None,
) -> SourceLinkView:
    """Unlink the project from a work source, named by its id or slug, by retiring the link; unlinking an unlinked
    link changes nothing. 404 for an unknown project or source, or a source it never linked; 409 for the built-in
    ``hub`` source, which every project draws from, and for a stale `If-Match`."""
    record = configurable_work_source(source, work_sources)
    link = links.source_link(project.project_id, record.work_source_id)
    if link is None:
        raise _not_found(f"project {project.slug} has no link to work source {record.slug!r}")
    try:
        unlinked = authoring.unlink_source(link, change_context(identity, door), if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _conflict(exc) from exc
    return _source_view(unlinked, record)


# --- Repository links --------------------------------------------------------------------------------------------


class RepositoryLinksLoader:
    """Read membership, landing positions, repository defaults and effective checks from one committed state."""

    def __init__(
        self,
        units: IHubReadUnits,
        links: IReadProjectLinks,
        repositories: IReadRepositoryRecordRepository,
        checks: IReadCheckRepository,
    ) -> None:
        self._units = units
        self._links = links
        self._repositories = repositories
        self._checks = checks

    def load(self, project: Project) -> RepositoryLinksView:
        with self._units.read() as transaction:
            standing = self._links.repositories_of(project.project_id, transaction=transaction)
            held = self._repositories.get_many([link.repository_id for link in standing], transaction=transaction)
            names = _check_names(project, self._checks, transaction=transaction) if standing else {}
        views = [_repository_view(link, held[link.repository_id], names) for link in standing]
        return RepositoryLinksView(
            repository_links=sorted(views, key=lambda view: landing_sort_key(view.position, view.slug))
        )


@router.get("/projects/{project}/repository-links", response_model=RepositoryLinksView, dependencies=[_VIEW_PROJECT])
@inject_sync
def list_repository_links(project: PathProject, loader: FromDishka[RepositoryLinksLoader]) -> RepositoryLinksView:
    """The project's standing repository links in landing order, each with its `position` — null when unranked.
    404 when the project is unknown."""
    return loader.load(project)


@router.put("/projects/{project}/repository-links/{repository}", response_model=RepositoryLinkView)
@inject_sync
def link_repository(
    identity: Linker,
    checks: FromDishka[IReadCheckRepository],
    project: PathProject,
    repository: PathRepository,
    door: RequestDoor,
    authoring: Authoring,
    if_match: IfMatch = None,
) -> RepositoryLinkView:
    """Link the project to a stored repository, retired or not — a first link, or a relink of one it unlinked; a
    standing link is left as it is. 404 for an unknown project or repository; 409 for a stale `If-Match` on a stored
    link."""
    try:
        link = authoring.link_repository(project, repository, change_context(identity, door), if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _conflict(exc) from exc
    return _repository_view(link, repository, _check_names(project, checks))


@router.patch("/projects/{project}/repository-links/{repository}", response_model=RepositoryLinkView)
@inject_sync
def patch_repository_link(
    identity: LinkEditor,
    checks: FromDishka[IReadCheckRepository],
    project: PathProject,
    repository: PathRepository,
    request: RepositoryLinkPatchRequest,
    door: RequestDoor,
    authoring: Authoring,
    links: LinkReads,
    if_match: IfMatch = None,
) -> RepositoryLinkView:
    """Apply only the fields present: `base_branch` names the link's own integration branch, and an explicit `null`
    clears it so the link inherits the repository's `base_branch` again. A patch that changes nothing writes nothing;
    whether the branch exists is not checked. 404 for an unknown project or a repository it never linked; 409 for a
    stale `If-Match` (naming the current revision); 422 on `base_branch` for a name that is no git branch name."""
    link = links.repository_link(project.project_id, repository.repository_id)
    if link is None:
        raise _not_found(f"project {project.slug} has no link to repository {repository.slug!r}")
    base_branch = request.base_branch if "base_branch" in request.model_fields_set else UNSET
    try:
        edited = authoring.set_base_branch(link, base_branch, change_context(identity, door), if_match=if_match)
    except ConfigFieldError as exc:
        raise _unprocessable(exc.field, exc.message) from exc
    except ConfigRevisionConflict as exc:
        raise _conflict(exc) from exc
    return _repository_view(edited, repository, _check_names(project, checks))


@router.post("/projects/{project}/repository-links/{repository}/retire", response_model=RepositoryLinkView)
@inject_sync
def unlink_repository(
    identity: LinkEditor,
    project: PathProject,
    repository: PathRepository,
    door: RequestDoor,
    authoring: Authoring,
    links: LinkReads,
    if_match: IfMatch = None,
) -> RepositoryLinkView:
    """Unlink the project from a repository by retiring the link; unlinking an unlinked link changes nothing. 404 for
    an unknown project or a repository it never linked; 409 for a stale `If-Match`."""
    link = links.repository_link(project.project_id, repository.repository_id)
    if link is None:
        raise _not_found(f"project {project.slug} has no link to repository {repository.slug!r}")
    try:
        unlinked = authoring.unlink_repository(link, change_context(identity, door), if_match=if_match)
    except ConfigRevisionConflict as exc:
        raise _conflict(exc) from exc
    return _repository_view(unlinked, repository, {})


# --- Landing order -----------------------------------------------------------------------------------------------


def _linked_repository(
    reference: str, field: str, project: Project, repositories: IReadRepositoryRecordRepository
) -> ConfiguredRepository:
    """The repository ``reference`` names, by id, slug or former slug; a reference naming none names no repository the
    project links."""
    found = repositories.resolve(reference)
    if found is None:
        raise RepositoryNotLinked(field, reference, project.slug)
    return found


@router.put("/projects/{project}/landing-order", response_model=RepositoryLinksView)
@inject_sync
def put_landing_order(
    identity: LinkEditor,
    loader: FromDishka[RepositoryLinksLoader],
    project: PathProject,
    request: LandingOrderRequest,
    door: RequestDoor,
    authoring: Authoring,
    repositories: RepositoryReads,
) -> RepositoryLinksView:
    """Rank `repositories` `1.0`, `2.0`, … in the list's order and leave every other linked repository unranked,
    writing a fact only for a link whose position changes — putting the order the project has writes nothing.
    Answers the project's links in their new order. 404 unknown project; 422 `repository_not_linked` for a
    repository the project does not link, and 422 for one named twice; 409 `landing_order_conflict` when concurrent
    landing-order writes keep changing the order between this one's read and its write."""
    try:
        ranked = [_linked_repository(ref, "repositories", project, repositories) for ref in request.repositories]
        authoring.order_repositories(project, ranked, change_context(identity, door))
    except ConfigFieldError as exc:
        raise _unprocessable(exc.field, exc.message, exc.code) from exc
    except LandingOrderConflict as exc:
        raise _landing_order_conflict(exc) from exc
    return loader.load(project)


@router.post("/projects/{project}/landing-order/position", response_model=RepositoryLinksView)
@inject_sync
def position_repository(
    identity: LinkEditor,
    loader: FromDishka[RepositoryLinksLoader],
    project: PathProject,
    request: LandingPositionRequest,
    door: RequestDoor,
    authoring: Authoring,
    repositories: RepositoryReads,
) -> RepositoryLinksView:
    """Move `repository` to just after `after_repository`, to the front when that is null, or to unranked with
    `unranked: true`, writing one fact at the midpoint between its new neighbours — after renumbering the ranked
    repositories `1.0`, `2.0`, … when no midpoint is left. Answers the project's links in their new order. 404 unknown
    project; 422 `repository_not_linked` for a repository the project does not link, and 422 on `after_repository`
    for a move both unranked and after a repository, after itself, or after an unranked repository; 409
    `landing_order_conflict` when concurrent landing-order writes keep changing the order between this one's read and
    its write."""
    try:
        repository = _linked_repository(request.repository, "repository", project, repositories)
        after = (
            None
            if request.after_repository is None
            else _linked_repository(request.after_repository, "after_repository", project, repositories)
        )
        authoring.position_repository(
            project, repository, change_context(identity, door), after=after, unranked=request.unranked
        )
    except ConfigFieldError as exc:
        raise _unprocessable(exc.field, exc.message, exc.code) from exc
    except LandingOrderConflict as exc:
        raise _landing_order_conflict(exc) from exc
    return loader.load(project)
