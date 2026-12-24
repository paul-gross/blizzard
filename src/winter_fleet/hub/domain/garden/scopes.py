"""Scope domain model — an operator-authored slug the hub stores and hands back, never
resolves.

Each scope belongs to one project, and its slug names it within that project. Minted when
its slug is first named in the project, by ``scope create`` or a routine naming an unseen
default (:class:`ScopeRegistry.resolve`). A configured record (``bzh:configured-record``)
whose retire/enable is a newest-fact-wins brake (``bzh:facts-not-status``)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import ClassVar, Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.changes import (
    RETIRED_FIELD,
    ChangeContext,
    ChangeOp,
    ConfigChange,
    FieldChange,
    RecordKind,
)
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.lifecycle import field_changes, require_revision, transition
from winter_fleet.hub.domain.garden.brake import ANY_STATE, ENABLED_ONLY, BrakeState, BrakeVerb
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType
from winter_fleet.hub.domain.projects.model import Project

_SLUG_PATTERN = re.compile(r"^[a-z0-9-]+$")
_DESCRIPTION = "description"


class ScopeSlugError(ValueError):
    """A scope slug is empty or outside ``[a-z0-9-]+`` — names the offending value."""


class ScopeSlugTakenError(ValueError):
    """A scope create lost the race to a concurrent mint of the same slug."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"a scope with slug {slug!r} already exists")
        self.slug = slug


@domain_model
@dataclass(frozen=True)
class ScopeSlug:
    """A validated scope slug — the only way to obtain one is :meth:`parse`."""

    value: str

    @classmethod
    def parse(cls, raw: str) -> ScopeSlug:
        if not raw or not _SLUG_PATTERN.fullmatch(raw):
            raise ScopeSlugError(f"scope slug must match [a-z0-9-]+, got {raw!r}")
        return cls(raw)


class ScopeVerb(StrEnum):
    """Every act that names an existing scope."""

    CREATE = "create"
    NAME_AS_DEFAULT = "name_as_default"
    EDIT_DESCRIPTION = "edit_description"
    RETIRE = "retire"
    ENABLE = "enable"
    LINK = "link"
    UNLINK = "unlink"
    RUN_AGAINST = "run_against"
    READ = "read"


@domain_model
@dataclass(frozen=True)
class ScopeEdit:
    """A sparse scope edit: :data:`UNSET` leaves the description; ``None`` is refused."""

    description: str | None | UnsetType = UNSET


@domain_model
@dataclass(frozen=True)
class Scope:
    """A stored scope — a configured record keyed by its ``scp_`` id and named by its slug
    within its project; ``retired`` derives from the newest lifecycle fact. Each verb returns
    the record with its :class:`ConfigChange`, or ``None`` when it changes nothing."""

    scope_id: str
    slug: str
    description: str
    created_at: datetime
    project_id: str
    revision: int = 1
    retired: bool = False

    #: Which verbs are legal from which brake state; retiring withdraws a scope from selection only.
    LEGAL_FROM: ClassVar[Mapping[ScopeVerb, frozenset[BrakeState]]] = {
        ScopeVerb.CREATE: ANY_STATE,
        ScopeVerb.NAME_AS_DEFAULT: ANY_STATE,
        ScopeVerb.EDIT_DESCRIPTION: ANY_STATE,
        ScopeVerb.RETIRE: ANY_STATE,
        ScopeVerb.ENABLE: ANY_STATE,
        ScopeVerb.LINK: ANY_STATE,
        ScopeVerb.UNLINK: ANY_STATE,
        ScopeVerb.RUN_AGAINST: ENABLED_ONLY,
        ScopeVerb.READ: ANY_STATE,
    }

    @property
    def name(self) -> str:
        """The key the scope's change rows and document entry carry — its slug."""
        return self.slug

    @property
    def handle(self) -> str:
        """The key the document apply addresses the scope by — its slug."""
        return self.slug

    @staticmethod
    def allows(verb: ScopeVerb, *, retired: bool) -> bool:
        """Whether ``verb`` is legal on a scope whose newest lifecycle fact reads
        ``retired``."""
        return BrakeState.of(retired=retired) in Scope.LEGAL_FROM[verb]

    @classmethod
    def new(
        cls, slug: ScopeSlug, description: str, ctx: ChangeContext, *, project_id: str, at: datetime
    ) -> tuple[Scope, ConfigChange]:
        """A fresh scope of ``project_id`` at revision 1, its id minted at ``at``, with its ``create`` change."""
        record = cls(
            scope_id=Id.mint_at(IdPrefix.SCOPE, at).value,
            slug=slug.value,
            description=description,
            created_at=at,
            project_id=project_id,
        )
        created = (FieldChange(_DESCRIPTION, None, description),)
        return record, record._change(ctx, 1, ChangeOp.CREATE, created, at)

    def _change(
        self, ctx: ChangeContext, revision: int, op: ChangeOp, changes: tuple[FieldChange, ...], at: datetime
    ) -> ConfigChange:
        """The change row a verb on this scope writes, in the scope's project."""
        return ConfigChange.of(ctx, RecordKind.SCOPE, self.slug, revision, op, changes, at, project_id=self.project_id)

    def require_revision(self, if_match: int | None) -> None:
        """:class:`ConfigRevisionConflict` when ``if_match`` names a revision other than the stored one."""
        require_revision(if_match, self.revision, kind="scope", key=self.slug)

    def edit(
        self, edit: ScopeEdit, ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[Scope, ConfigChange] | None:
        """Apply a sparse edit, legal from either state. The revision check comes first, even
        for an edit that changes nothing."""
        self.require_revision(if_match)
        if edit.description is UNSET:
            return None
        if edit.description is None:
            raise ConfigFieldError(_DESCRIPTION, "must not be null")
        changes = field_changes(((_DESCRIPTION, self.description, edit.description),))
        if not changes:
            return None
        edited = replace(self, description=edit.description, revision=self.revision + 1)
        return edited, self._change(ctx, edited.revision, ChangeOp.EDIT, changes, at)

    def set_retired(
        self, retired: bool, ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[Scope, ConfigChange] | None:
        """Retire or enable; ``None`` when the scope already stands there (a redundant verb writes nothing)."""
        self.require_revision(if_match)
        op = transition(self.retired, retired)
        if op is None:
            return None
        moved = replace(self, revision=self.revision + 1, retired=retired)
        flip = field_changes(((RETIRED_FIELD, self.retired, retired),))
        return moved, self._change(ctx, moved.revision, op, flip, at)


#: A scope mint the caller commits in its own transaction: the record and its ``create`` change.
ScopeMint = tuple[Scope, ConfigChange]


# --- Repository seams (I-prefix, read/write split — bzh:repository-split) ----


class IReadScopeRepository(Protocol):
    """Read-only scope access. A slug names a scope within a project; :meth:`list_all` reads every
    project of the tenant unless it is given one."""

    def get(self, project_id: str, slug: str) -> Scope | None: ...

    def get_many(self, project_id: str, slugs: Sequence[str]) -> dict[str, Scope]:
        """The scopes of ``project_id`` named ``slugs``, keyed by slug — :meth:`get`'s batched plural
        (``bzh:bulk-reconstitution``); a slug no scope holds is absent."""
        ...

    def list_all(self, project_id: str | None = None) -> list[Scope]:
        """Every scope, newest first — of ``project_id`` only when it is given."""
        ...

    def is_retired(self, project_id: str, slug: str) -> bool:
        """Whether the newest lifecycle fact reads retired.

        ``False`` for a slug with no lifecycle fact at all — every freshly minted scope
        starts enabled."""
        ...

    def retired_slugs(self, project_id: str) -> set[str]:
        """Every slug of ``project_id`` whose newest lifecycle fact reads retired — the bulk
        counterpart to :meth:`is_retired`, mirroring
        ``IReadGraphRepository.retired_graph_ids``."""
        ...


class IWriteScopeRepository(IReadScopeRepository, Protocol):
    """Adds the scope writes; each write commits its ``change`` in the same transaction as the
    record write."""

    def ensure(self, record: Scope, *, change: ConfigChange, transaction: Transaction | None = None) -> Scope:
        """Insert ``record`` with its ``create`` change if its slug is unseen in its project;
        otherwise read back the stored scope (and its id) unchanged and write nothing — first-write-wins, never
        overwriting a stored description. Joining ``transaction``, a racing mint of the slug rolls back only the
        insert's savepoint, and the unit reads back the winner."""
        ...

    def update(self, record: Scope, *, from_revision: int, change: ConfigChange) -> Scope:
        """Compare-and-set ``from_revision``, writing ``record``'s description and revision;
        :class:`ConfigRevisionConflict` when the stored revision has moved."""
        ...

    def record_lifecycle(
        self, record: Scope, *, retired: bool, from_revision: int, at: datetime, by: str, change: ConfigChange
    ) -> Scope:
        """Append the ``scope.retired``/``scope.enabled`` fact and move the revision to
        ``record.revision``, as one compare-and-set on ``from_revision``."""
        ...


class ScopeRegistry:
    """Mint-on-name and edit over the scope repository."""

    def __init__(self, *, scopes: IWriteScopeRepository, clock: IClock) -> None:
        self._scopes = scopes
        self._clock = clock

    def ensure(self, project: Project, slug: ScopeSlug, ctx: ChangeContext, *, description: str = "") -> Scope:
        """Mint ``slug`` in ``project`` if unseen there, else return the existing scope unchanged."""
        return self.mint(project, slug, ctx, description=description)[0]

    def mint(
        self, project: Project, slug: ScopeSlug, ctx: ChangeContext, *, description: str = ""
    ) -> tuple[Scope, bool]:
        """:meth:`ensure`, beside whether this call wrote the scope — false when the project held it already or a
        racing mint won — the one mint path ``scope create`` takes."""
        existing, mint = self.resolve(project.project_id, slug, ctx, description=description)
        if mint is None:
            return existing, False
        record, change = mint
        stored = self._scopes.ensure(record, change=change)
        return stored, stored.scope_id == record.scope_id

    def resolve(
        self, project_id: str, slug: ScopeSlug, ctx: ChangeContext, *, description: str = ""
    ) -> tuple[Scope, ScopeMint | None]:
        """The scope ``slug`` names in ``project_id`` and, when the project holds none so, the mint the caller
        commits in its own transaction — how a routine naming an unseen default scope mints it. The same slug in
        another project is another scope."""
        existing = self._scopes.get(project_id, slug.value)
        if existing is not None:
            return existing, None
        mint = Scope.new(slug, description, ctx, project_id=project_id, at=self._clock.now())
        return mint[0], mint

    def edit(self, scope: Scope, edit: ScopeEdit, ctx: ChangeContext, *, if_match: int | None = None) -> Scope:
        """Apply a sparse edit — never touches the slug. An edit that changes nothing writes nothing."""
        decided = scope.edit(edit, ctx, if_match=if_match, at=self._clock.now())
        if decided is None:
            return scope
        edited, change = decided
        return self._scopes.update(edited, from_revision=scope.revision, change=change)


class ScopeLifecycle:
    """Set or clear a scope's retired brake without touching its row's fields."""

    def __init__(self, *, scopes: IWriteScopeRepository, clock: IClock) -> None:
        self._scopes = scopes
        self._clock = clock

    def retire(self, scope: Scope, ctx: ChangeContext, *, by: str, if_match: int | None = None) -> Scope:
        """Append ``scope.retired``, recording ``by`` on the fact. Retiring a retired scope writes nothing."""
        return self._record(scope, BrakeVerb.RETIRE, ctx, by=by, if_match=if_match)

    def enable(self, scope: Scope, ctx: ChangeContext, *, by: str, if_match: int | None = None) -> Scope:
        """Append ``scope.enabled``. Enabling an enabled scope writes nothing."""
        return self._record(scope, BrakeVerb.ENABLE, ctx, by=by, if_match=if_match)

    def _record(self, scope: Scope, verb: BrakeVerb, ctx: ChangeContext, *, by: str, if_match: int | None) -> Scope:
        now = self._clock.now()
        decided = scope.set_retired(verb.records_retired, ctx, if_match=if_match, at=now)
        if decided is None:
            return scope
        moved, change = decided
        return self._scopes.record_lifecycle(
            moved, retired=verb.records_retired, from_revision=scope.revision, at=now, by=by, change=change
        )
