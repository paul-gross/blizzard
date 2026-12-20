"""The project record: its id, validated slug and name, the create and edit verbs, and the seams.

A project is a configured record (``bzh:configured-record``) with no retire or enable verb: once created it stays. Its
id is its identity; the slug is an editable handle unique within the tenant, and the name is only ever shown."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import NewType, Protocol

from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.project_colors import HexColor, ProjectColor
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, ConfigChange, FieldChange, RecordKind
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.lifecycle import (
    field_changes,
    require_revision,
    slug_left_for,
)
from winter_fleet.hub.domain.kernel.slugs import NAME_MAX, SLUG_MAX, DisplayName, Slug
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType
from winter_fleet.hub.domain.projects.color import parse_color

ProjectId = NewType("ProjectId", str)

#: The mutable fields, in the order a diff lists them.
_FIELDS = ("slug", "name", "description", "color")


class ProjectSlugTaken(Exception):
    """Another project of the tenant holds ``slug`` as its current slug."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"project slug {slug} is already taken")
        self.slug = slug


class ProjectRequired(Exception):
    """A call that needs a project named none, and the tenant does not hold exactly one — lists the ones it holds."""

    def __init__(self, projects: tuple[Project, ...]) -> None:
        slugs = ", ".join(project.slug for project in projects) or "none"
        super().__init__(f"name a project (this tenant holds: {slugs})")
        self.projects = projects


@domain_model
@dataclass(frozen=True)
class ProjectSlug(Slug):
    """A project's slug, in the shared slug grammar."""

    @classmethod
    def parse(cls, raw: str) -> ProjectSlug:
        """:class:`ConfigFieldError` on ``slug`` when ``raw`` is not a well-formed slug."""
        slug = cls.of(raw)
        if slug is None:
            raise ConfigFieldError(
                "slug",
                f"must be 1-{SLUG_MAX} lowercase letters, digits and single inner hyphens, got {raw!r}",
            )
        return slug


@domain_model
@dataclass(frozen=True)
class ProjectName(DisplayName):
    """A project's display name, in the shared display-name grammar."""

    @classmethod
    def parse(cls, raw: str) -> ProjectName:
        """:class:`ConfigFieldError` on ``name`` when ``raw`` is blank, too long, or padded."""
        name = cls.of(raw)
        if name is None:
            raise ConfigFieldError(
                "name", f"must be 1-{NAME_MAX} characters with no leading or trailing whitespace, got {raw!r}"
            )
        return name


@domain_model
@dataclass(frozen=True)
class ProjectEdit:
    """A sparse edit: :data:`UNSET` leaves a field."""

    slug: str | UnsetType = UNSET
    name: str | UnsetType = UNSET
    description: str | UnsetType = UNSET
    color: str | UnsetType = UNSET


@domain_model
@dataclass(frozen=True)
class Project:
    """A stored project. ``slug`` and ``name`` hold parsed values; nothing references a project by either.

    Each verb returns the record to write with the :class:`ConfigChange` committed beside it, or ``None`` when the verb
    changes nothing and so writes nothing. A project's change rows are keyed by its id and carry it as their
    ``project_id``."""

    project_id: ProjectId
    slug: str
    name: str
    description: str
    color: ProjectColor | HexColor
    revision: int
    created_at: datetime

    @classmethod
    def new(
        cls,
        slug: str,
        name: str | None,
        color: ProjectColor | HexColor,
        ctx: ChangeContext,
        *,
        at: datetime,
        description: str = "",
    ) -> tuple[Project, ConfigChange]:
        """A new project in ``color``, the color its creator decided; a ``name`` of ``None`` is the slug."""
        parsed = ProjectSlug.parse(slug).value
        record = cls(
            project_id=ProjectId(Id.mint_at(IdPrefix.PROJECT, at).value),
            slug=parsed,
            name=parsed if name is None else ProjectName.parse(name).value,
            description=description,
            color=color,
            revision=1,
            created_at=at,
        )
        return record, record._change(ctx, ChangeOp.CREATE, _diff(None, record), at)

    def require_revision(self, if_match: int | None) -> None:
        """:class:`ConfigRevisionConflict` when ``if_match`` names a revision other than the stored one."""
        require_revision(if_match, self.revision, kind="project", key=self.project_id)

    def edit(
        self, edit: ProjectEdit, ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[Project, ConfigChange] | None:
        """Apply a sparse edit. The revision check comes first, even for an edit that changes nothing; a set field is
        validated whether or not it differs."""
        self.require_revision(if_match)
        edited = replace(
            self,
            slug=self.slug if edit.slug is UNSET else ProjectSlug.parse(edit.slug).value,
            name=self.name if edit.name is UNSET else ProjectName.parse(edit.name).value,
            description=self.description if edit.description is UNSET else edit.description,
            color=self.color if edit.color is UNSET else parse_color(edit.color),
        )
        changes = _diff(self, edited)
        if not changes:
            return None
        edited = replace(edited, revision=self.revision + 1)
        return edited, edited._change(ctx, ChangeOp.EDIT, changes, at)

    def slug_left_for(self, edited: Project) -> str | None:
        """The slug this record leaves when ``edited`` replaces it — ``None`` when the slug stays."""
        return slug_left_for(self.slug, edited.slug)

    def _change(self, ctx: ChangeContext, op: ChangeOp, changes: tuple[FieldChange, ...], at: datetime) -> ConfigChange:
        return ConfigChange.of(
            ctx, RecordKind.PROJECT, self.project_id, self.revision, op, changes, at, project_id=self.project_id
        )


def _diff(old: Project | None, new: Project) -> tuple[FieldChange, ...]:
    """The fields that differ, by wire name; with no ``old`` (a create), every field against ``None``."""
    return field_changes((name, None if old is None else getattr(old, name), getattr(new, name)) for name in _FIELDS)


def sole_project(projects: Sequence[Project]) -> Project:
    """The tenant's project for a call that names none: the only one it holds. :class:`ProjectRequired`, listing them,
    when it holds several (or none)."""
    if len(projects) != 1:
        raise ProjectRequired(tuple(projects))
    return projects[0]


class IReadProjectRepository(Protocol):
    """Read-only project operations, within one tenant."""

    def get(self, project_id: ProjectId, *, transaction: ReadTransaction | None = None) -> Project | None: ...

    def get_many(
        self, project_ids: list[ProjectId], *, transaction: ReadTransaction | None = None
    ) -> dict[ProjectId, Project]:
        """Every named project that exists, keyed by id (``bzh:bulk-reconstitution``). Joins ``transaction`` when
        given."""
        ...

    def list_all(self) -> list[Project]:
        """Every project of the tenant, ordered by slug."""
        ...

    def get_by_slug(self, slug: ProjectSlug) -> Project | None:
        """The project whose current slug is ``slug``."""
        ...

    def get_by_former_slug(self, slug: ProjectSlug) -> Project | None:
        """The project that left ``slug``, while no project holds it again."""
        ...

    def resolve(self, value: str) -> Project | None:
        """The project an id or slug names (:func:`winter_fleet.hub.domain.projects.resolve.resolve`)."""
        ...


class IWriteProjectRepository(IReadProjectRepository, Protocol):
    """Adds the project writes; each commits ``change`` in the same transaction as the record write."""

    def create(self, record: Project, *, change: ConfigChange) -> Project:
        """Insert, taking ``record.slug`` from any project that left it. :class:`ProjectSlugTaken` when a project
        holds it as its current slug."""
        ...

    def update(self, record: Project, *, from_revision: int, left_slug: str | None, change: ConfigChange) -> Project:
        """Compare-and-set ``from_revision``, writing ``record``'s fields and revision; :class:`ConfigRevisionConflict`
        when the stored revision has moved. When ``left_slug`` is set the slug moves in the same transaction: the
        former-slug row holding the new slug is removed and ``left_slug`` becomes this project's former slug at
        ``change.recorded_at``, replacing any earlier holder. :class:`ProjectSlugTaken` when another project holds the
        new slug as its current one."""
        ...
