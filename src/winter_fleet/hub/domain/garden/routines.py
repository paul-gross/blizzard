"""Routine domain model — an operator-authored pointer at a graph, a default scope, and
run-defaults the hub hands back unresolved.

``routine_id`` is a surrogate key; the immutable ``slug`` is the lineage and handle and keys its change
rows (``bzh:configured-record``); ``name`` is a free, editable display name. :class:`RoutineAuthoring` mints an
unseen default scope and requires the named graph resolve to an enabled mint."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import ClassVar, Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config import lifecycle
from winter_fleet.hub.domain.config.changes import (
    RETIRED_FIELD,
    ChangeContext,
    ChangeOp,
    ConfigChange,
    FieldChange,
    RecordKind,
)
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.garden.brake import ANY_STATE, ENABLED_ONLY, BrakeState, BrakeVerb
from winter_fleet.hub.domain.garden.scopes import (
    IWriteScopeRepository,
    Scope,
    ScopeMint,
    ScopeRegistry,
    ScopeSlug,
    ScopeSlugError,
)
from winter_fleet.hub.domain.graph.harnesses import validated_harnesses
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType
from winter_fleet.hub.domain.projects.model import Project
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.ports import ClearedReference
from winter_fleet.hub.domain.urgency.services import UrgencyReferences

#: The mutable fields, in the order a diff lists them.
_FIELDS = (
    "name",
    "graph_name",
    "default_scope_slug",
    "default_model",
    "default_effort",
    "default_harnesses",
    "default_urgency_id",
)
#: The fields an edit may set but never clear.
_REQUIRED_FIELDS = ("name", "graph_name", "default_scope_slug", "default_model", "default_harnesses")
#: The wire name of the routine's default urgency on a request and a refusal.
DEFAULT_URGENCY_FIELD = "default_urgency"
#: The wire name a link or unlink reports the routine's linked set under.
SCOPES_FIELD = "scopes"


class RoutineSlugTakenError(ValueError):
    """A routine create names an already-existing routine slug."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"a routine with slug {slug!r} already exists")
        self.slug = slug


class RoutineSlugImmutableError(ValueError):
    """A routine edit tries to change the slug — refused, naming the current one."""

    def __init__(self, current_slug: str) -> None:
        super().__init__(f"a routine's slug is immutable — currently {current_slug!r}")
        self.current_slug = current_slug


class RoutineSlugError(ValueError):
    """A routine create states a slug outside the scope-slug shape."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"routine slug must match [a-z0-9-]+, got {slug!r}")
        self.slug = slug


class RoutineGraphUnresolvedError(ValueError):
    """A routine create or edit names a graph with no enabled mint."""

    def __init__(self, graph_name: str) -> None:
        super().__init__(f"no enabled graph named {graph_name!r} exists")
        self.graph_name = graph_name


class RoutineDefaultScopeUnlinkError(ValueError):
    """An unlink names a routine's own default scope — refused, since the routine's
    default scope is always a member of its own set."""

    def __init__(self, routine_id: str, scope_slug: str) -> None:
        super().__init__(f"routine {routine_id!r}'s default scope {scope_slug!r} cannot be unlinked")
        self.routine_id = routine_id
        self.scope_slug = scope_slug


class RoutineScopeOtherProject(ValueError):
    """A routine named a scope of another project as its default or in its linked set: a routine's scopes are
    always its own project's."""

    def __init__(self, routine_slug: str, scope_slug: str) -> None:
        super().__init__(f"scope {scope_slug!r} belongs to another project than routine {routine_slug!r}")
        self.routine_slug = routine_slug
        self.scope_slug = scope_slug


class RoutineVerb(StrEnum):
    """Every act addressed at a routine by slug or id."""

    CREATE = "create"
    EDIT = "edit"
    RETIRE = "retire"
    ENABLE = "enable"
    LINK_SCOPE = "link_scope"
    UNLINK_SCOPE = "unlink_scope"
    RUN = "run"
    READ = "read"


@domain_model
@dataclass(frozen=True)
class RoutineEdit:
    """A sparse routine edit: :data:`UNSET` leaves a field. ``slug`` may only restate the
    current one and ``name`` sets the display name; ``None`` clears ``default_effort`` or ``default_urgency_id`` and is
    refused on every other field."""

    slug: str | None | UnsetType = UNSET
    name: str | None | UnsetType = UNSET
    graph_name: str | None | UnsetType = UNSET
    default_scope_slug: ScopeSlug | None | UnsetType = UNSET
    default_model: Sequence[str] | None | UnsetType = UNSET
    default_effort: str | None | UnsetType = UNSET
    default_harnesses: Sequence[str] | None | UnsetType = UNSET
    default_urgency_id: UrgencyId | None | UnsetType = UNSET


def require_slug_free(holder: Routine | None, slug: str) -> None:
    """A slug already held — by an enabled or a retired routine, which keeps its slug as
    lineage — refuses a create, never merged."""
    if holder is not None:
        raise RoutineSlugTakenError(slug)


def stated_handle(slug: str | None, name: str | None) -> str:
    """The handle a routine states: its slug, else its name; stating neither is refused."""
    handle = slug if slug is not None else name
    if handle is None:
        raise ConfigFieldError("slug", "a routine states a slug, a name, or both")
    return handle


def resolved_handle(slug: str | None, name: str | None) -> tuple[str, str]:
    """The ``(slug, name)`` a create resolves to: each stated value as stated, the missing one the other's value.
    Only a **stated** slug is checked against the scope-slug shape; a slug taken from ``name`` is not, as no routine
    name has ever been shape-checked."""
    stated_handle(slug, name)
    if slug is not None:
        try:
            ScopeSlug.parse(slug)
        except ScopeSlugError as exc:
            raise RoutineSlugError(slug) from exc
    resolved_slug = slug if slug is not None else name
    resolved_name = name if name is not None else slug
    assert resolved_slug is not None and resolved_name is not None
    return resolved_slug, resolved_name


def require_graph_resolves(graph: Graph | None, graph_name: str) -> Graph:
    """``graph`` is the enabled mint ``graph_name`` resolves to, if any; none refuses."""
    if graph is None:
        raise RoutineGraphUnresolvedError(graph_name)
    return graph


def require_graph_change_resolves(current: str | None, stated: str, resolves: Callable[[str], bool]) -> None:
    """A routine's graph is checked when it is created (``current`` is ``None``) or moved to another
    graph, and refused when ``stated`` does not resolve to an enabled one. Restating the graph a
    routine already points at is not pointing, so it is accepted without resolving."""
    if stated != current and not resolves(stated):
        raise RoutineGraphUnresolvedError(stated)


@domain_model
@dataclass(frozen=True)
class Routine:
    """A stored routine. ``retired`` derives from the newest lifecycle fact.

    Each verb returns the record to write with the :class:`ConfigChange` committed beside it,
    or ``None`` when the verb changes nothing and so writes nothing."""

    routine_id: str
    slug: str
    name: str
    graph_name: str
    default_scope_slug: str
    created_at: datetime
    project_id: str
    default_model: list[str] = field(default_factory=list[str])
    default_effort: str | None = None
    # The routine's default harness preference, `default_model`'s shape: empty is no preference.
    default_harnesses: list[str] = field(default_factory=list[str])
    # The urgency a run takes when nothing above the routine names one; ``None`` takes the tenant's.
    default_urgency_id: UrgencyId | None = None
    revision: int = 1
    retired: bool = False

    #: Which verbs are legal from which brake state; a retired routine refuses only a run.
    LEGAL_FROM: ClassVar[Mapping[RoutineVerb, frozenset[BrakeState]]] = {
        RoutineVerb.CREATE: frozenset(),
        RoutineVerb.EDIT: ANY_STATE,
        RoutineVerb.RETIRE: ANY_STATE,
        RoutineVerb.ENABLE: ANY_STATE,
        RoutineVerb.LINK_SCOPE: ANY_STATE,
        RoutineVerb.UNLINK_SCOPE: ANY_STATE,
        RoutineVerb.RUN: ENABLED_ONLY,
        RoutineVerb.READ: ANY_STATE,
    }

    @staticmethod
    def allows(verb: RoutineVerb, *, retired: bool) -> bool:
        """Whether ``verb`` is legal on a routine whose newest lifecycle fact reads
        ``retired``."""
        return BrakeState.of(retired=retired) in Routine.LEGAL_FROM[verb]

    @classmethod
    def new(
        cls,
        *,
        project_id: str,
        graph_name: str,
        default_scope_slug: str,
        default_model: Sequence[str],
        default_effort: str | None,
        default_harnesses: Sequence[str],
        ctx: ChangeContext,
        at: datetime,
        slug: str | None = None,
        name: str | None = None,
        default_urgency_id: UrgencyId | None = None,
    ) -> tuple[Routine, ConfigChange]:
        """A new routine of ``project_id`` at revision 1 pointing at ``default_scope_slug``, a scope of the same
        project, with its ``create`` change. The routine's id is minted here, from ``at``; its slug and display
        name resolve from the stated ones (:func:`resolved_handle`)."""
        resolved_slug, resolved_name = resolved_handle(slug, name)
        record = cls(
            routine_id=Id.mint_at(IdPrefix.ROUTINE, at).value,
            slug=resolved_slug,
            name=resolved_name,
            graph_name=graph_name,
            default_scope_slug=default_scope_slug,
            created_at=at,
            project_id=project_id,
            default_model=list(default_model),
            default_effort=default_effort,
            default_harnesses=validated_harnesses(list(default_harnesses)),
            default_urgency_id=default_urgency_id,
        )
        return record, record._change(ctx, 1, ChangeOp.CREATE, record._diff(None), at)

    @property
    def handle(self) -> str:
        """The key the document apply addresses the routine by — its slug."""
        return self.slug

    def _change(
        self, ctx: ChangeContext, revision: int, op: ChangeOp, changes: tuple[FieldChange, ...], at: datetime
    ) -> ConfigChange:
        """The change row a verb on this routine writes, in the routine's project."""
        return ConfigChange.of(
            ctx, RecordKind.ROUTINE, self.slug, revision, op, changes, at, project_id=self.project_id
        )

    def require_revision(self, if_match: int | None) -> None:
        """:class:`ConfigRevisionConflict` when ``if_match`` names a revision other than the stored one."""
        lifecycle.require_revision(if_match, self.revision, kind="routine", key=self.slug)

    def edit(
        self, edit: RoutineEdit, ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[Routine, ConfigChange] | None:
        """Apply a sparse edit, legal from either state. The revision check comes first, even
        for an edit that changes nothing; a ``slug`` other than the current one refuses — a
        routine's slug is its lineage."""
        self.require_revision(if_match)
        if edit.slug is not UNSET and edit.slug != self.slug:
            raise RoutineSlugImmutableError(self.slug)
        merged = self._merged(edit)
        changes = merged._diff(self)
        if not changes:
            return None
        edited = replace(merged, revision=self.revision + 1)
        return edited, self._change(ctx, edited.revision, ChangeOp.EDIT, changes, at)

    def set_retired(
        self, retired: bool, ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[Routine, ConfigChange] | None:
        """Retire or enable; ``None`` when the routine already stands there (a redundant verb writes nothing)."""
        self.require_revision(if_match)
        op = lifecycle.transition(self.retired, retired)
        if op is None:
            return None
        moved = replace(self, revision=self.revision + 1, retired=retired)
        flip = lifecycle.field_changes(((RETIRED_FIELD, self.retired, retired),))
        return moved, self._change(ctx, moved.revision, op, flip, at)

    def with_scopes(
        self, linked: Sequence[str], scopes: Sequence[str], ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[Routine, ConfigChange] | None:
        """Move the linked set from ``linked`` to ``scopes`` — an ``edit`` whose diff field is
        ``scopes``; ``None`` when the set is unchanged."""
        self.require_revision(if_match)
        old, new = sorted(set(linked)), sorted(set(scopes))
        changes = lifecycle.field_changes(((SCOPES_FIELD, old, new),))
        if not changes:
            return None
        moved = replace(self, revision=self.revision + 1)
        return moved, self._change(ctx, moved.revision, ChangeOp.EDIT, changes, at)

    def require_own_scope(self, scope: Scope) -> None:
        """:class:`RoutineScopeOtherProject` unless ``scope`` belongs to this routine's project."""
        if scope.project_id != self.project_id:
            raise RoutineScopeOtherProject(self.slug, scope.slug)

    def require_unlinkable(self, scope: Scope) -> None:
        """The routine's own default scope never leaves its set."""
        if scope.slug == self.default_scope_slug:
            raise RoutineDefaultScopeUnlinkError(self.routine_id, scope.slug)

    def effective_scope_slug(self, override: ScopeSlug | None) -> ScopeSlug:
        """The scope a run acts on: the override when one is named, else the
        routine's own default."""
        return override if override is not None else ScopeSlug.parse(self.default_scope_slug)

    def _merged(self, edit: RoutineEdit) -> Routine:
        """This routine with every set field of ``edit`` applied; ``None`` is refused naming
        the field, except on ``default_effort``, which it clears."""
        changes: dict[str, object] = {}
        for name in _REQUIRED_FIELDS:
            value = getattr(edit, name)
            if value is None:
                raise ConfigFieldError(name, "must not be null")
            if value is not UNSET:
                changes[name] = value
        if isinstance(edit.default_scope_slug, ScopeSlug):
            changes["default_scope_slug"] = edit.default_scope_slug.value
        if edit.default_model is not UNSET and edit.default_model is not None:
            changes["default_model"] = list(edit.default_model)
        if edit.default_harnesses is not UNSET and edit.default_harnesses is not None:
            changes["default_harnesses"] = validated_harnesses(list(edit.default_harnesses))
        if edit.default_effort is not UNSET:
            changes["default_effort"] = edit.default_effort
        if edit.default_urgency_id is not UNSET:
            changes["default_urgency_id"] = edit.default_urgency_id
        return replace(self, **changes)

    def _diff(self, old: Routine | None) -> tuple[FieldChange, ...]:
        """The fields that differ from ``old``, by wire name. With no ``old`` (a create),
        every field is listed against ``None``."""
        return lifecycle.field_changes(
            (name, None if old is None else getattr(old, name), getattr(self, name)) for name in _FIELDS
        )


# --- Repository seams (I-prefix, read/write split — bzh:repository-split) ----


class IReadRoutineRepository(Protocol):
    """Read-only routine access. A slug names a routine within a project; :meth:`list_all` reads every project
    of the tenant."""

    def get(self, routine_id: str) -> Routine | None: ...

    def get_by_slug(self, project_id: str, slug: str) -> Routine | None: ...

    def get_many_by_slug(self, project_id: str, slugs: Sequence[str]) -> dict[str, Routine]:
        """The routines of ``project_id`` holding ``slugs``, keyed by slug — ``get_by_slug``'s batched plural
        (``bzh:bulk-reconstitution``); a slug no routine holds is absent."""
        ...

    def list_all(self, project_id: str | None = None) -> list[Routine]:
        """Every routine, newest first — of ``project_id`` only when it is given."""
        ...

    def is_retired(self, routine_id: str) -> bool:
        """Whether ``routine_id``'s newest lifecycle fact reads retired.

        ``False`` for a routine with no lifecycle fact at all — every freshly minted
        routine starts enabled."""
        ...

    def retired_ids(self) -> set[str]:
        """Every routine id whose newest lifecycle fact reads retired —
        the bulk counterpart to :meth:`is_retired`, mirroring
        ``IReadScopeRepository.retired_slugs``."""
        ...


class IWriteRoutineRepository(IReadRoutineRepository, Protocol):
    """Adds the routine writes; each write commits its ``change`` in the same transaction as the record write."""

    def create(
        self,
        routine: Routine,
        *,
        change: ConfigChange,
        transaction: Transaction | None = None,
    ) -> Routine:
        """Insert the routine row and link its default scope into the routine's set. A ``slug`` another routine
        already holds — a create that lost the race to it — raises :class:`RoutineSlugTakenError`."""
        ...

    def update(
        self,
        routine: Routine,
        *,
        from_revision: int,
        change: ConfigChange,
        transaction: Transaction | None = None,
    ) -> Routine:
        """Compare-and-set ``from_revision``, writing everything but ``slug``/``routine_id`` and linking the default
        into the routine's set; :class:`ConfigRevisionConflict` when the stored revision has moved."""
        ...

    def link(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        """Link the scope ``scope_slug`` names in ``routine``'s project into its set as one compare-and-set on
        ``from_revision``."""
        ...

    def unlink(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        """Unlink ``scope_slug`` from ``routine``'s set as one compare-and-set on
        ``from_revision``, committing ``change`` with it."""
        ...

    def naming_urgency(self, urgency_id: UrgencyId, *, transaction: Transaction) -> list[Routine]:
        """Every routine of the tenant whose default urgency is ``urgency_id``, read in ``transaction``."""
        ...

    def clear_default_urgency(
        self,
        routine: Routine,
        *,
        from_revision: int,
        urgency_id: UrgencyId,
        change: ConfigChange,
        transaction: Transaction,
    ) -> bool:
        """Write ``routine`` — its default urgency cleared — and ``change``, only while the stored routine stands at
        ``from_revision`` and still names ``urgency_id``; whether it wrote. A routine that moved writes nothing."""
        ...

    def record_lifecycle(
        self, routine: Routine, *, retired: bool, from_revision: int, at: datetime, by: str, change: ConfigChange
    ) -> Routine:
        """Append the ``routine.retired``/``routine.enabled`` fact and move the revision to
        ``routine.revision``, as one compare-and-set on ``from_revision``."""
        ...


# --- The routine_scopes join reads (I-prefix — bzh:repository-split); its writes are the routine's ---


class IReadRoutineScopeRepository(Protocol):
    """Read-only access to a routine's linked scopes."""

    def list_scopes(self, routine_id: str) -> list[str]:
        """Every scope slug linked to ``routine_id``, sorted."""
        ...

    def list_scopes_for(self, routine_ids: Sequence[str]) -> dict[str, list[str]]:
        """``list_scopes`` for every id in ``routine_ids``, keyed by id — each id present,
        its list empty when nothing links to it."""
        ...

    def links_for(self, routine_ids: Sequence[str]) -> dict[str, dict[str, datetime | None]]:
        """Every link of ``routine_ids`` in one read, by routine id then scope slug in slug order, each beside when
        it was made — ``None`` for a link made before links were stamped; each id present, its map empty when
        nothing links to it."""
        ...

    def list_routines(self, scope_id: str) -> list[str]:
        """Every routine id linked to the scope ``scope_id``, sorted — the reverse direction
        of :meth:`list_scopes`."""
        ...


class RoutineAuthoring:
    """Create and edit a routine, minting its default scope on demand and linking it into
    the routine's own `routine_scopes` set, so the default is always a member of that set. A write naming a default
    urgency is one unit holding that urgency's lock, confirming it live under the lock (:class:`UrgencyReferences`)."""

    def __init__(
        self,
        *,
        routines: IWriteRoutineRepository,
        graphs: IReadGraphRepository,
        scopes: IWriteScopeRepository,
        scope_registry: ScopeRegistry,
        urgencies: UrgencyReferences,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._routines = routines
        self._graphs = graphs
        self._scopes = scopes
        self._scope_registry = scope_registry
        self._urgencies = urgencies
        self._transactions = transactions
        self._clock = clock

    @contextmanager
    def _unit(self, scope_mint: ScopeMint | None, named: Mapping[str, UrgencyId]) -> Generator[Transaction | None]:
        """The unit a routine write joins: the urgency's locked unit when it names one, else a plain unit when it
        mints its default scope, else none. The scope mint lands in it first, so a refused routine write leaves it
        unwritten."""
        with (
            self._transactions.begin() if scope_mint is not None and not named else self._urgencies.held(named)
        ) as transaction:
            if scope_mint is not None:
                record, change = scope_mint
                self._scopes.ensure(record, change=change, transaction=transaction)
            yield transaction

    def _resolves(self, graph_name: str) -> bool:
        return self._graphs.get_enabled_by_name(graph_name) is not None

    def create(
        self,
        *,
        project: Project,
        graph_name: str,
        default_scope_slug: ScopeSlug,
        ctx: ChangeContext,
        slug: str | None = None,
        name: str | None = None,
        default_model: list[str] | None = None,
        default_effort: str | None = None,
        default_harnesses: list[str] | None = None,
        default_urgency: Urgency | None = None,
    ) -> Routine:
        """Create a routine in ``project``; its slug is free and its default scope resolves (or mints) within
        that project, and its default urgency, when named, is live."""
        project_id = project.project_id
        harnesses = validated_harnesses(default_harnesses or [])
        resolved_slug, _ = resolved_handle(slug, name)
        require_slug_free(self._routines.get_by_slug(project_id, resolved_slug), resolved_slug)
        require_graph_change_resolves(None, graph_name, self._resolves)
        scope, scope_mint = self._scope_registry.resolve(project_id, default_scope_slug, ctx)
        urgency_id = None if default_urgency is None else default_urgency.urgency_id
        routine, change = Routine.new(
            project_id=project_id,
            slug=slug,
            name=name,
            graph_name=graph_name,
            default_scope_slug=scope.slug,
            default_model=default_model or [],
            default_effort=default_effort,
            default_harnesses=harnesses,
            default_urgency_id=urgency_id,
            ctx=ctx,
            at=self._clock.now(),
        )
        routine.require_own_scope(scope)
        with self._unit(scope_mint, _named(urgency_id)) as transaction:
            return self._routines.create(routine, change=change, transaction=transaction)

    def edit(self, routine: Routine, edit: RoutineEdit, ctx: ChangeContext, *, if_match: int | None = None) -> Routine:
        """Apply a sparse edit. Graph resolution and default-scope minting run only when their
        field is present and, for the graph, changes it; an edit that changes nothing writes nothing. A new default is
        linked; a previous default is deliberately left linked — the routine still sweeps
        it, and a set larger than its default is legal. A default urgency the edit newly names is held live while it
        lands; one it leaves is the revision's to guard, since a retire clearing it moves the revision."""
        decided = routine.edit(edit, ctx, if_match=if_match, at=self._clock.now())
        if isinstance(edit.graph_name, str):
            require_graph_change_resolves(routine.graph_name, edit.graph_name, self._resolves)
        if decided is None:
            return routine
        edited, change = decided
        scope_mint = None
        if isinstance(edit.default_scope_slug, ScopeSlug):
            scope, scope_mint = self._scope_registry.resolve(routine.project_id, edit.default_scope_slug, ctx)
            routine.require_own_scope(scope)
        named = None if edited.default_urgency_id == routine.default_urgency_id else edited.default_urgency_id
        with self._unit(scope_mint, _named(named)) as transaction:
            return self._routines.update(edited, from_revision=routine.revision, change=change, transaction=transaction)


def _named(urgency_id: UrgencyId | None) -> dict[str, UrgencyId]:
    return {} if urgency_id is None else {DEFAULT_URGENCY_FIELD: urgency_id}


class RoutineUrgencyClearing:
    """A retire's clearing of the routine defaults naming the retiring urgency: each such routine is edited to name
    none, with its own ``revision`` and change row, in the retire's unit."""

    def __init__(self, *, routines: IWriteRoutineRepository) -> None:
        self._routines = routines

    def clear(
        self, urgency: Urgency, ctx: ChangeContext, *, at: datetime, transaction: Transaction
    ) -> list[ClearedReference]:
        # A routine a concurrent edit moved since the read is read again; one moved off the urgency drops out.
        cleared_ids: list[ClearedReference] = []
        while naming := self._routines.naming_urgency(urgency.urgency_id, transaction=transaction):
            for routine in naming:
                decided = routine.edit(RoutineEdit(default_urgency_id=None), ctx, if_match=None, at=at)
                assert decided is not None, "a routine naming the urgency always clears"
                cleared, change = decided
                if self._routines.clear_default_urgency(
                    cleared,
                    from_revision=routine.revision,
                    urgency_id=urgency.urgency_id,
                    change=change,
                    transaction=transaction,
                ):
                    cleared_ids.append(ClearedReference(RecordKind.ROUTINE, routine.routine_id, routine.project_id))
        return cleared_ids


class RoutineScopeMembership:
    """Manage a routine's `routine_scopes` set — link/unlink take the
    already-resolved `Routine` and `Scope` objects (`bzh:domain-takes-objects`). Each is a
    routine ``edit`` whose diff field is ``scopes``; one that changes nothing writes nothing."""

    def __init__(
        self, *, routines: IWriteRoutineRepository, routine_scopes: IReadRoutineScopeRepository, clock: IClock
    ) -> None:
        self._routines = routines
        self._routine_scopes = routine_scopes
        self._clock = clock

    def link(self, routine: Routine, scope: Scope, ctx: ChangeContext, *, if_match: int | None = None) -> Routine:
        """Link `scope` into `routine`'s set; a no-op if it is already linked. Refused when `scope` belongs to
        another project than `routine`."""
        routine.require_own_scope(scope)
        linked = self._routine_scopes.list_scopes(routine.routine_id)
        decided = routine.with_scopes(linked, [*linked, scope.slug], ctx, if_match=if_match, at=self._clock.now())
        if decided is None:
            return routine
        moved, change = decided
        return self._routines.link(moved, scope.slug, from_revision=routine.revision, change=change)

    def unlink(self, routine: Routine, scope: Scope, ctx: ChangeContext, *, if_match: int | None = None) -> Routine:
        """Unlink `scope` from `routine`'s set; a no-op if it is not linked. Refused when
        `scope` is `routine`'s own default: a routine's default scope is always a
        member of its own set, and when `scope` belongs to another project than `routine`."""
        routine.require_own_scope(scope)
        routine.require_unlinkable(scope)
        linked = self._routine_scopes.list_scopes(routine.routine_id)
        kept = [slug for slug in linked if slug != scope.slug]
        decided = routine.with_scopes(linked, kept, ctx, if_match=if_match, at=self._clock.now())
        if decided is None:
            return routine
        moved, change = decided
        return self._routines.unlink(moved, scope.slug, from_revision=routine.revision, change=change)


class RoutineLifecycle:
    """Set or clear a routine's retired brake without touching its row's fields — the
    ``ScopeLifecycle`` shape."""

    def __init__(self, *, routines: IWriteRoutineRepository, clock: IClock) -> None:
        self._routines = routines
        self._clock = clock

    def retire(self, routine: Routine, ctx: ChangeContext, *, by: str, if_match: int | None = None) -> Routine:
        """Append ``routine.retired``, recording ``by`` on the fact. Retiring a retired routine writes nothing."""
        return self._record(routine, BrakeVerb.RETIRE, ctx, by=by, if_match=if_match)

    def enable(self, routine: Routine, ctx: ChangeContext, *, by: str, if_match: int | None = None) -> Routine:
        """Append ``routine.enabled``. Enabling an enabled routine writes nothing."""
        return self._record(routine, BrakeVerb.ENABLE, ctx, by=by, if_match=if_match)

    def _record(
        self, routine: Routine, verb: BrakeVerb, ctx: ChangeContext, *, by: str, if_match: int | None
    ) -> Routine:
        now = self._clock.now()
        decided = routine.set_retired(verb.records_retired, ctx, if_match=if_match, at=now)
        if decided is None:
            return routine
        moved, change = decided
        return self._routines.record_lifecycle(
            moved, retired=verb.records_retired, from_revision=routine.revision, at=now, by=by, change=change
        )
