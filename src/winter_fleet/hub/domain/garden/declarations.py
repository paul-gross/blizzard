"""Scope and routine entries of a configuration document (``bzh:config-apply``).

Each entry carries the garden rules a document write is held to, with one departure from the verbs: an
apply never mints a scope implicitly, so a routine entry may only name a scope that is stored or declared
in the same document — of the routine's own project. An entry is told apart by its project and its slug or name,
so two projects may each declare a scope of one slug."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.apply import DeclaredReferences
from winter_fleet.hub.domain.config.changes import ChangeContext, ConfigChange
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.records import NamedRetirableConfiguredRecord
from winter_fleet.hub.domain.garden.routines import (
    SCOPES_FIELD,
    Routine,
    RoutineEdit,
    RoutineGraphUnresolvedError,
    RoutineSlugError,
    require_graph_change_resolves,
    resolved_handle,
    stated_handle,
)
from winter_fleet.hub.domain.garden.scopes import Scope, ScopeEdit, ScopeSlug, ScopeSlugError
from winter_fleet.hub.domain.graph.harnesses import InvalidHarnesses, validated_harnesses
from winter_fleet.hub.domain.urgency.model import UrgencyId


@domain_model
@dataclass(frozen=True)
class ScopeDeclaration:
    """A scope the document names by slug within ``project_id``: its create description, and the sparse edit of
    what it states."""

    name: str
    description: str
    edit: ScopeEdit
    project_id: str

    @property
    def handle(self) -> str:
        return self.name

    @property
    def key(self) -> tuple[str, str]:
        return (self.project_id, self.name)

    def check(self, refs: DeclaredReferences, stored: NamedRetirableConfiguredRecord | None) -> None:
        try:
            ScopeSlug.parse(self.name)
        except ScopeSlugError as exc:
            raise ConfigFieldError("slug", str(exc)) from exc

    def create(self, ctx: ChangeContext, *, at: datetime) -> tuple[Scope, ConfigChange]:
        return Scope.new(ScopeSlug.parse(self.name), self.description, ctx, project_id=self.project_id, at=at)

    def edit_record(
        self, record: NamedRetirableConfiguredRecord, ctx: ChangeContext, *, at: datetime
    ) -> tuple[Scope, ConfigChange] | None:
        assert isinstance(record, Scope)
        return record.edit(self.edit, ctx, if_match=None, at=at)

    def settle(
        self, record: NamedRetirableConfiguredRecord, refs: DeclaredReferences, ctx: ChangeContext, *, at: datetime
    ) -> None:
        return None


@domain_model
@dataclass(frozen=True)
class RoutineDeclaration:
    """A routine the document names within ``project_id``, by ``slug`` or — in the older form — by ``name`` alone:
    its create fields, the sparse edit of what it states, and the linked scope set it states (``None`` leaves the
    stored set). At least one of ``slug`` and ``name`` is stated."""

    slug: str | None
    name: str | None
    graph_name: str
    default_scope_slug: str
    default_model: Sequence[str]
    default_effort: str | None
    default_harnesses: Sequence[str]
    edit: RoutineEdit
    project_id: str
    scopes: Sequence[str] | None = None
    default_urgency_id: UrgencyId | None = None

    @property
    def handle(self) -> str:
        """The key the stored routine is found by."""
        return self._stated_handle()

    def _stated_handle(self) -> str:
        """The slug the entry states, else its name."""
        return stated_handle(self.slug, self.name)

    @property
    def key(self) -> tuple[str, str]:
        return (self.project_id, self.handle)

    def check(self, refs: DeclaredReferences, stored: NamedRetirableConfiguredRecord | None) -> None:
        """The graph resolves to an enabled one when the entry creates the routine or moves it to another
        graph, and every scope it names is stored or declared in its project; the harness preference is
        well-formed."""
        try:
            validated_harnesses(list(self.default_harnesses))
        except InvalidHarnesses as exc:
            raise ConfigFieldError("default_harnesses", str(exc)) from exc
        if stored is None and self.slug is not None:
            try:
                resolved_handle(self.slug, self.name)
            except RoutineSlugError as exc:
                raise ConfigFieldError("slug", str(exc)) from exc
        try:
            require_graph_change_resolves(
                stored.graph_name if isinstance(stored, Routine) else None,
                self.graph_name,
                lambda name: name in refs.enabled_graphs,
            )
        except RoutineGraphUnresolvedError as exc:
            raise ConfigFieldError("graph_name", str(exc)) from exc
        if (self.project_id, self.default_scope_slug) not in refs.scopes:
            raise ConfigFieldError("default_scope_slug", _unknown_scope(self.default_scope_slug))
        for slug in self.scopes or ():
            if (self.project_id, slug) not in refs.scopes:
                raise ConfigFieldError(SCOPES_FIELD, _unknown_scope(slug))

    def create(self, ctx: ChangeContext, *, at: datetime) -> tuple[Routine, ConfigChange]:
        return Routine.new(
            project_id=self.project_id,
            slug=self.slug,
            name=self.name,
            graph_name=self.graph_name,
            default_scope_slug=self.default_scope_slug,
            default_model=self.default_model,
            default_effort=self.default_effort,
            default_harnesses=self.default_harnesses,
            default_urgency_id=self.default_urgency_id,
            ctx=ctx,
            at=at,
        )

    def edit_record(
        self, record: NamedRetirableConfiguredRecord, ctx: ChangeContext, *, at: datetime
    ) -> tuple[Routine, ConfigChange] | None:
        assert isinstance(record, Routine)
        return record.edit(self.edit, ctx, if_match=None, at=at)

    def settle(
        self, record: NamedRetirableConfiguredRecord, refs: DeclaredReferences, ctx: ChangeContext, *, at: datetime
    ) -> tuple[Routine, ConfigChange] | None:
        """Move the linked set to the stated one; the routine's default scope always stays a member."""
        assert isinstance(record, Routine)
        if self.scopes is None:
            return None
        linked = {*refs.linked_scopes.get(self.key, ()), record.default_scope_slug}
        stated = {*self.scopes, record.default_scope_slug}
        return record.with_scopes(sorted(linked), sorted(stated), ctx, if_match=None, at=at)


def _unknown_scope(slug: str) -> str:
    return f"scope {slug!r} is neither stored nor declared in this document, in the routine's project"
