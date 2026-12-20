"""Projects in a configuration document, and the project a document entry or a legacy import acts in
(``bzh:config-apply``); the ``projects`` section is planned here for :mod:`winter_fleet.hub.domain.config.apply`.

Each entry declares a project by slug, its name and description, the sources and repositories it links — a stated
list is the whole set, an omitted one left as stored — its ``landing_order``, and its ``repository_branches``, each
planned after the links. A slug some project left is refused, naming it."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TypeVar

from winter_fleet.foundation.roles import collaborator, domain_model
from winter_fleet.hub.domain.config.apply import (
    PROJECTS_SECTION,
    ApplyEntryRefused,
    ApplyPlan,
    EntryOutcome,
    PlannedPosition,
    PlannedWrite,
)
from winter_fleet.hub.domain.config.carry_over import IImportLinks, LegacyImportRefused
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, ConfigChange, FieldChange, RecordKind
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.records import ConfiguredLink, ConfiguredRecord
from winter_fleet.hub.domain.config.repositories import REPOSITORY_KIND, RepositoryId, RepositoryRef
from winter_fleet.hub.domain.config.work_sources import (
    WORK_SOURCE_KIND,
    BuiltInWorkSource,
    WorkSourceId,
    WorkSourceRef,
    require_configurable,
)
from winter_fleet.hub.domain.kernel import id_or_slug
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.slugs import Slug
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.projects.color import ColorPick, decide_color, parse_color
from winter_fleet.hub.domain.projects.links import RepositoryLink, SourceLink
from winter_fleet.hub.domain.projects.model import (
    IReadProjectRepository,
    Project,
    ProjectEdit,
    ProjectId,
    ProjectRequired,
    ProjectSlug,
    sole_project,
)
from winter_fleet.hub.domain.projects.order import RankedLink, in_landing_order, whole_order
from winter_fleet.hub.domain.projects.resolve import locate

SOURCES_FIELD = "sources"
REPOSITORIES_FIELD = "repositories"
LANDING_ORDER_FIELD = "landing_order"
REPOSITORY_BRANCHES_FIELD = "repository_branches"
PROJECT_FIELD = "project"

_Link = TypeVar("_Link", SourceLink, RepositoryLink)


class EntryProjectRequired(ConfigFieldError):
    """A scope or routine entry names no project, and the tenant — as the apply leaves it — does not hold exactly
    one; lists the projects it holds."""

    def __init__(self, required: ProjectRequired) -> None:
        super().__init__(PROJECT_FIELD, str(required))
        self.projects = required.projects


@domain_model
@dataclass(frozen=True)
class ProjectDeclaration:
    """A project the document names by slug: the sparse edit of its name, description and color; the sources and
    repositories it links and the repositories it ranks in landing order, each named by id, slug or a slug the record
    left; and the base branch of each linked repository naming its own, the rest inheriting. ``None`` leaves the
    stored links, order or branches."""

    slug: str
    edit: ProjectEdit
    sources: tuple[str, ...] | None = None
    repositories: tuple[str, ...] | None = None
    landing_order: tuple[str, ...] | None = None
    repository_branches: Mapping[str, str] | None = None


@domain_model
@dataclass(frozen=True)
class StoredProjects:
    """What the edge loaded: every project of the tenant; the project that left each slug the document names that no
    project holds; every stored link of a declared project, unlinked ones included, by ``(project id, target id)``;
    the work sources and repositories stored or declared — retired ones included — each kind with the record that
    left each referenced slug no record of it holds; and the landing-order sequence of each stored project an entry
    orders, read before its links."""

    projects: tuple[Project, ...]
    former: Mapping[str, Project] = field(default_factory=dict[str, Project])
    source_links: Mapping[tuple[str, str], SourceLink] = field(default_factory=dict[tuple[str, str], SourceLink])
    repository_links: Mapping[tuple[str, str], RepositoryLink] = field(
        default_factory=dict[tuple[str, str], RepositoryLink]
    )
    sources: tuple[WorkSourceRef, ...] = ()
    former_sources: Mapping[str, WorkSourceRef] = field(default_factory=dict[str, WorkSourceRef])
    repositories: tuple[RepositoryRef, ...] = ()
    former_repositories: Mapping[str, RepositoryRef] = field(default_factory=dict[str, RepositoryRef])
    landing_seqs: Mapping[ProjectId, int] = field(default_factory=dict[ProjectId, int])


@domain_model
@dataclass(frozen=True)
class ProjectsPlan:
    """The planned ``projects`` section, and the tenant's projects as the apply leaves them."""

    section: ApplyPlan
    projects: tuple[Project, ...]
    former: Mapping[str, Project] = field(default_factory=dict[str, Project])

    def project_of(self, section: str, index: int, reference: str | None) -> Project:
        """The project a scope or routine entry acts in: the one ``reference`` names — by id, by slug, or by a slug it
        left — or, naming none, the tenant's only project as the apply leaves it. :class:`ApplyEntryRefused` at the
        entry when the reference names no project, or none is named and the tenant does not hold exactly one."""
        try:
            if reference is None:
                try:
                    return sole_project(self.projects)
                except ProjectRequired as exc:
                    raise EntryProjectRequired(exc) from exc
            match = locate(reference, _PlannedLookup(self))
            if match is None:
                raise ConfigFieldError(PROJECT_FIELD, f"project {reference!r} is neither stored nor declared")
            return match.project
        except ConfigFieldError as exc:
            raise ApplyEntryRefused(section, index, exc) from exc


@collaborator
@dataclass(frozen=True)
class PlannedRepositories:
    """Resolves a repository reference — an id, a current slug, or a slug the repository left — against the
    repositories as the apply leaves them: those stored plus those the document declares."""

    repositories: tuple[RepositoryRef, ...]
    former: Mapping[str, RepositoryRef] = field(default_factory=dict[str, RepositoryRef])

    def get(self, repository_id: RepositoryId) -> RepositoryRef | None:
        return next((r for r in self.repositories if r.repository_id == repository_id), None)

    def get_by_slug(self, slug: Slug) -> RepositoryRef | None:
        return next((r for r in self.repositories if r.slug == slug.value), None)

    def get_by_former_slug(self, slug: Slug) -> RepositoryRef | None:
        return self.former.get(slug.value)

    def resolve(self, reference: str) -> RepositoryRef | None:
        return id_or_slug.resolve(reference, REPOSITORY_KIND, self)


@collaborator
@dataclass(frozen=True)
class PlannedWorkSources:
    """Resolves a work-source reference — an id, a current slug, or a slug the source left — against the work sources
    as the apply leaves them: those stored plus those the document declares."""

    sources: tuple[WorkSourceRef, ...]
    former: Mapping[str, WorkSourceRef] = field(default_factory=dict[str, WorkSourceRef])

    def get(self, work_source_id: WorkSourceId) -> WorkSourceRef | None:
        return next((r for r in self.sources if r.work_source_id == work_source_id), None)

    def get_by_slug(self, slug: Slug) -> WorkSourceRef | None:
        return next((r for r in self.sources if r.slug == slug.value), None)

    def get_by_former_slug(self, slug: Slug) -> WorkSourceRef | None:
        return self.former.get(slug.value)

    def resolve(self, reference: str) -> WorkSourceRef | None:
        return id_or_slug.resolve(reference, WORK_SOURCE_KIND, self)


@collaborator
@dataclass(frozen=True)
class _PlannedLookup:
    """Resolves a reference against the projects as the apply leaves them."""

    plan: ProjectsPlan

    def get(self, project_id: ProjectId) -> Project | None:
        return next((p for p in self.plan.projects if p.project_id == project_id), None)

    def get_by_slug(self, slug: ProjectSlug) -> Project | None:
        return next((p for p in self.plan.projects if p.slug == slug.value), None)

    def get_by_former_slug(self, slug: ProjectSlug) -> Project | None:
        return self.plan.former.get(slug.value)


def plan_projects(
    declared: Sequence[ProjectDeclaration],
    stored: StoredProjects,
    ctx: ChangeContext,
    *,
    pick: ColorPick,
    at: datetime,
) -> ProjectsPlan:
    """The writes and outcome rows that bring the stored projects and their links to ``declared``, and the projects
    the tenant then holds. A project created with no color takes the one least used among the projects as the earlier
    entries left them. :class:`ApplyEntryRefused` at the first entry that cannot be applied."""
    current = {project.slug: project for project in stored.projects}
    repositories = PlannedRepositories(stored.repositories, stored.former_repositories)
    sources = PlannedWorkSources(stored.sources, stored.former_sources)
    writes: list[PlannedWrite] = []
    outcomes: list[EntryOutcome] = []
    positions: list[PlannedPosition] = []
    seen: set[str] = set()
    for index, entry in enumerate(declared):
        try:
            if entry.slug in seen:
                raise ConfigFieldError("slug", f"{entry.slug!r} is named twice in this document")
            seen.add(entry.slug)
            planned = _Entry(index, writes, outcomes, positions)
            record = planned.project(
                entry, current.get(ProjectSlug.parse(entry.slug).value), stored, current.values(), pick, ctx, at
            )
            current[record.slug] = record
            planned.links(
                record,
                _source_targets(entry.sources, sources),
                stored.source_links,
                SourceLink.new,
                ctx,
                at,
                {ref.work_source_id: ref.slug for ref in stored.sources},
            )
            repository_targets = _repository_targets(entry.repositories, repositories)
            planned.links(
                record,
                repository_targets,
                stored.repository_links,
                RepositoryLink.new,
                ctx,
                at,
                {ref.repository_id: ref.slug for ref in stored.repositories},
            )
            if entry.landing_order is not None:
                planned.order(
                    record,
                    _ordered(entry.landing_order, repositories),
                    _landing_links(record, repository_targets, stored.repository_links, repositories),
                    stored.landing_seqs.get(record.project_id, 0),
                    ctx,
                    at,
                )
            if entry.repository_branches is not None:
                planned.branches(
                    record,
                    _branched(entry.repository_branches, repositories),
                    stored.repository_links,
                    ctx,
                    at,
                    {ref.repository_id: ref.slug for ref in stored.repositories},
                )
            if not planned.written:
                outcomes.append(EntryOutcome(RecordKind.PROJECT, entry.slug, None))
        except ConfigFieldError as exc:
            raise ApplyEntryRefused(PROJECTS_SECTION, index, exc) from exc
    return ProjectsPlan(
        section=ApplyPlan(
            tuple(writes),
            tuple(outcomes),
            tuple(positions),
            locks=tuple(sorted({lock for write in writes if (lock := _link_lock(write.record)) is not None})),
        ),
        projects=tuple(sorted(current.values(), key=lambda p: p.slug)),
        former=stored.former,
    )


@collaborator
@dataclass
class _Entry:
    """The writes one project entry plans, and whether it planned any."""

    index: int
    writes: list[PlannedWrite]
    outcomes: list[EntryOutcome]
    positions: list[PlannedPosition]
    written: bool = False
    #: Each repository link this entry wrote, as the write leaves it, by repository id.
    repository_links: dict[str, RepositoryLink] = field(default_factory=dict[str, RepositoryLink])

    def project(
        self,
        entry: ProjectDeclaration,
        record: Project | None,
        stored: StoredProjects,
        siblings: Iterable[Project],
        pick: ColorPick,
        ctx: ChangeContext,
        at: datetime,
    ) -> Project:
        """The project after the entry: created, edited in the fields it states, or as stored."""
        if record is None:
            left = stored.former.get(entry.slug)
            if left is not None:
                raise ConfigFieldError(
                    "slug",
                    f"{entry.slug!r} is a slug project {left.slug!r} ({left.project_id}) left; "
                    f"name that project by its current slug, or choose another",
                )
            if entry.edit.name is UNSET:
                raise ConfigFieldError("name", "a project this document creates needs a name")
            description = "" if entry.edit.description is UNSET else entry.edit.description
            color = (
                decide_color(None, lambda: (sibling.color for sibling in siblings), pick)
                if entry.edit.color is UNSET
                else parse_color(entry.edit.color)
            )
            created, change = Project.new(entry.slug, entry.edit.name, color, ctx, at=at, description=description)
            self._write(RecordKind.PROJECT, created.slug, created, None, change)
            return created
        decided = record.edit(entry.edit, ctx, if_match=None, at=at)
        if decided is None:
            return record
        edited, change = decided
        self._write(RecordKind.PROJECT, edited.slug, edited, record.revision, change)
        return edited

    def links(
        self,
        project: Project,
        targets: Mapping[str, str] | None,
        stored: Mapping[tuple[str, str], _Link],
        new: Callable[..., tuple[_Link, ConfigChange]],
        ctx: ChangeContext,
        at: datetime,
        slugs: Mapping[str, str],
    ) -> None:
        """Link every target listed, and unlink every standing link the list leaves out; nothing for an unstated list.
        ``targets`` maps each listed link target — a source's or a repository's id — to the slug the outcome row
        shows; ``slugs`` names an unlinked target the same way."""
        if targets is None:
            return
        for target, shown in targets.items():
            link = stored.get((project.project_id, target))
            if link is None:
                created, change = new(project, target, ctx, at=at)
                self._write(created.KIND, f"{project.slug}/{shown}", created, None, change)
                continue
            self._move(project, link, link.relink(ctx, if_match=None, at=at), shown)
        for (project_id, target), link in sorted(stored.items()):
            if project_id == project.project_id and target not in targets:
                self._move(project, link, link.unlink(ctx, if_match=None, at=at), slugs.get(target, target))

    def branches(
        self,
        project: Project,
        branches: Mapping[RepositoryId, str],
        stored: Mapping[tuple[str, str], RepositoryLink],
        ctx: ChangeContext,
        at: datetime,
        slugs: Mapping[str, str],
    ) -> None:
        """Give each repository ``branches`` names its branch, and clear the branch of every other repository the
        project links as the entry leaves its links; a repository the project does not link is refused."""
        held = {
            target: link
            for (project_id, target), link in stored.items()
            if project_id == project.project_id and target not in self.repository_links
        }
        linked = {target: link for target, link in (held | self.repository_links).items() if link.linked}
        for target in branches:
            if target not in linked:
                raise ConfigFieldError(
                    REPOSITORY_BRANCHES_FIELD,
                    f"{slugs.get(target, target)!r} is not a repository project {project.slug!r} links",
                )
        for target, link in sorted(linked.items()):
            try:
                decided = link.set_base_branch(branches.get(RepositoryId(target)), ctx, if_match=None, at=at)
            except ConfigFieldError as exc:
                raise ConfigFieldError(REPOSITORY_BRANCHES_FIELD, exc.message) from exc
            self._move(project, link, decided, slugs.get(target, target))

    def order(
        self,
        project: Project,
        ordered: Sequence[tuple[RepositoryId, str]],
        links: Sequence[RankedLink],
        seq: int,
        ctx: ChangeContext,
        at: datetime,
    ) -> None:
        """Rank ``ordered`` — each repository's id and slug — and leave every other of ``links`` unranked, planning a
        fact only for a link whose position changes, each landing only on ``seq``, the landing-order sequence
        ``links`` were read on; its outcome row shows the ranked repositories before and after."""
        facts = whole_order(
            links, [repository_id for repository_id, _ in ordered], project=project.slug, field=LANDING_ORDER_FIELD
        )
        before = [link.slug for link in in_landing_order(links) if link.position is not None]
        after = [slug for _, slug in ordered]
        if not facts or before == after:
            return
        self.positions.extend(
            PlannedPosition(
                PROJECTS_SECTION,
                self.index,
                project.project_id,
                fact.repository_id,
                fact.position,
                seq,
                at,
                ctx.actor,
            )
            for fact in facts
        )
        self.outcomes.append(
            EntryOutcome(
                RecordKind.PROJECT, project.slug, ChangeOp.EDIT, (FieldChange(LANDING_ORDER_FIELD, before, after),)
            )
        )
        self.written = True

    def _move(self, project: Project, link: _Link, decided: tuple[_Link, ConfigChange] | None, shown: str) -> None:
        if decided is not None:
            moved, change = decided
            self._write(moved.KIND, f"{project.slug}/{shown}", moved, link.revision, change)

    def _write(
        self,
        kind: RecordKind,
        key: str,
        record: Project | SourceLink | RepositoryLink,
        from_revision: int | None,
        change: ConfigChange,
    ) -> None:
        if isinstance(record, RepositoryLink):
            self.repository_links[record.repository_id] = record
        self.writes.append(PlannedWrite(PROJECTS_SECTION, self.index, record, from_revision, change))
        self.outcomes.append(EntryOutcome(kind, key, change.op, change.diff))
        self.written = True


def _source_targets(references: tuple[str, ...] | None, sources: PlannedWorkSources) -> dict[str, str] | None:
    """The sources a project entry lists — each reference resolved to the source's id, shown as its current slug.
    Every reference is checked before any link is planned: the built-in hub source links every project already, and a
    reference must name a source stored or declared in the document."""
    if references is None:
        return None
    targets: dict[str, str] = {}
    for reference in references:
        try:
            require_configurable(reference)
        except BuiltInWorkSource as exc:
            raise ConfigFieldError(SOURCES_FIELD, str(exc)) from exc
        found = sources.resolve(reference)
        if found is None:
            raise ConfigFieldError(SOURCES_FIELD, f"{reference!r} is neither stored nor declared in this document")
        targets[found.work_source_id] = found.slug
    return targets


def _repository_targets(references: tuple[str, ...] | None, repositories: PlannedRepositories) -> dict[str, str] | None:
    """The repositories a project entry lists — each reference resolved to the repository's id, shown as its current
    slug. A reference must name a repository stored or declared in the document."""
    if references is None:
        return None
    targets: dict[str, str] = {}
    for reference in references:
        found = repositories.resolve(reference)
        if found is None:
            raise ConfigFieldError(REPOSITORIES_FIELD, f"{reference!r} is neither stored nor declared in this document")
        targets[found.repository_id] = found.slug
    return targets


def _ordered(references: tuple[str, ...], repositories: PlannedRepositories) -> list[tuple[RepositoryId, str]]:
    """The repositories a ``landing_order`` lists, in its order — each reference resolved to the repository's id and
    current slug. A reference must name a repository stored or declared in the document."""
    ordered: list[tuple[RepositoryId, str]] = []
    for reference in references:
        found = repositories.resolve(reference)
        if found is None:
            raise ConfigFieldError(
                LANDING_ORDER_FIELD, f"{reference!r} is neither stored nor declared in this document"
            )
        ordered.append((found.repository_id, found.slug))
    return ordered


def _branched(branches: Mapping[str, str], repositories: PlannedRepositories) -> dict[RepositoryId, str]:
    """The base branches a ``repository_branches`` map names — each reference resolved to the repository's id. A
    reference must name a repository stored or declared in the document, and each repository once."""
    resolved: dict[RepositoryId, str] = {}
    for reference, branch in branches.items():
        found = repositories.resolve(reference)
        if found is None:
            raise ConfigFieldError(
                REPOSITORY_BRANCHES_FIELD, f"{reference!r} is neither stored nor declared in this document"
            )
        if found.repository_id in resolved:
            raise ConfigFieldError(REPOSITORY_BRANCHES_FIELD, f"{found.slug!r} is named twice")
        resolved[found.repository_id] = branch
    return resolved


def _landing_links(
    project: Project,
    targets: Mapping[str, str] | None,
    stored: Mapping[tuple[str, str], RepositoryLink],
    repositories: PlannedRepositories,
) -> list[RankedLink]:
    """The project's repository links as its entry leaves them, each with the position it stands at: the repositories
    a stated ``repositories`` list names, or else the standing stored links. A link the entry creates is unranked, and
    one it relinks keeps the position it had."""
    if targets is None:
        standing = {
            target: link.position
            for (project_id, target), link in stored.items()
            if project_id == project.project_id and link.linked
        }
        slugs = {target: _slug_of(target, repositories) for target in standing}
    else:
        standing = {}
        for target in targets:
            held = stored.get((project.project_id, target))
            standing[target] = None if held is None else held.position
        slugs = dict(targets)
    return [RankedLink(RepositoryId(target), slugs[target], position) for target, position in standing.items()]


def _slug_of(repository_id: str, repositories: PlannedRepositories) -> str:
    found = repositories.get(RepositoryId(repository_id))
    return repository_id if found is None else found.slug


class ImportLinks:
    """Links the work sources and repositories a legacy import creates to the tenant's only project. A tenant holding
    several is refused, naming them: the import names no project."""

    def __init__(self, projects: IReadProjectRepository) -> None:
        self._projects = projects

    def links(
        self,
        work_sources: Sequence[WorkSourceId],
        repositories: Sequence[RepositoryId],
        ctx: ChangeContext,
        *,
        at: datetime,
    ) -> tuple[tuple[SourceLink | RepositoryLink, ConfigChange], ...]:
        try:
            project = sole_project(self._projects.list_all())
        except ProjectRequired as exc:
            slugs = ", ".join(project.slug for project in exc.projects) or "none"
            raise LegacyImportRefused(
                f"the import links what it creates to the tenant's only project, and this tenant holds {slugs}"
            ) from exc
        return (
            *(SourceLink.new(project, work_source_id, ctx, at=at) for work_source_id in work_sources),
            *(RepositoryLink.new(project, name, ctx, at=at) for name in repositories),
        )


_project_record_conforms: type[ConfiguredRecord] = Project


_source_link_record_conforms: type[ConfiguredLink] = SourceLink


_repository_link_record_conforms: type[ConfiguredLink] = RepositoryLink


_import_links_conforms: type[IImportLinks] = ImportLinks


def _link_lock(record: object) -> LockKey | None:
    """The key a planned link write relies on (:meth:`SourceLink.lock`); ``None`` for any other write."""
    return record.lock() if isinstance(record, SourceLink | RepositoryLink) else None
