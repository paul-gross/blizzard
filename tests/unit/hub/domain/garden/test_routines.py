"""``RoutineAuthoring``, ``RoutineScopeMembership``, and ``RoutineLifecycle`` (unit tier) over
fake repositories — a duplicate name is refused on create, the sparse edit's name
immutability and null refusals, revisions and change rows, writes that change nothing
writing nothing, an unresolved graph name refused naming it, and naming an unseen default
scope minting it through the real :class:`ScopeRegistry` — the
``tests/unit/hub/domain/graph/test_lifecycle_service.py`` isolation shape (``bzh:domain-core``)."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, TypedDict, Unpack, cast

import pytest

from tests.support.urgency import urgency
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.project_colors import ProjectColor
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, ConfigChange, Door, FieldChange, RecordKind
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.garden.routines import (
    IReadRoutineScopeRepository,
    IWriteRoutineRepository,
    Routine,
    RoutineAuthoring,
    RoutineDefaultScopeUnlinkError,
    RoutineEdit,
    RoutineGraphUnresolvedError,
    RoutineLifecycle,
    RoutineScopeMembership,
    RoutineSlugError,
    RoutineSlugImmutableError,
    RoutineSlugTakenError,
    RoutineUrgencyClearing,
    require_graph_change_resolves,
    resolved_handle,
    stated_handle,
)
from winter_fleet.hub.domain.garden.scopes import IWriteScopeRepository, Scope, ScopeMint, ScopeRegistry, ScopeSlug
from winter_fleet.hub.domain.graph.harnesses import InvalidHarnesses
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.locks import HubLock, LockKey
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, Transaction
from winter_fleet.hub.domain.projects.model import Project, ProjectId
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId, UrgencyRetired, UrgencyUnknown
from winter_fleet.hub.domain.urgency.ports import IReadUrgencyRepository, urgency_lock
from winter_fleet.hub.domain.urgency.services import UrgencyReferences

_PROJECT = "proj_test"


def _project() -> Project:
    return Project(
        project_id=ProjectId(_PROJECT),
        slug="test",
        name="test",
        description="",
        color=ProjectColor.TEAL,
        revision=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_GRAPH = Graph(graph_id="gr_1", name="alpha", entry_node_id="nd_1", nodes=[], edges=[], created_at=_T0)


@dataclass
class _FakeGraphs:
    """Only ``get_enabled_by_name`` is live — the one seam ``RoutineAuthoring`` reads."""

    resolvable: dict[str, Graph] = field(default_factory=lambda: {"alpha": _GRAPH})

    def get_enabled_by_name(self, name: str) -> Graph | None:
        return self.resolvable.get(name)

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


def _as_read_graphs(fake: _FakeGraphs) -> IReadGraphRepository:
    return cast(IReadGraphRepository, fake)


_CTX = ChangeContext(actor="usr_1", door=Door.CLI)


@dataclass
class _FakeScopeRepo:
    """Only ``get`` and ``ensure`` are live; ``ensure`` records each mint beside the unit it joined."""

    stored: dict[str, Scope] = field(default_factory=dict[str, Scope])
    mints: list[ScopeMint] = field(default_factory=list[ScopeMint])
    units: list[Transaction | None] = field(default_factory=list[Transaction | None])

    def get(self, project_id: str, slug: str) -> Scope | None:
        stored = self.stored.get(slug)
        return stored if stored is not None and stored.project_id == project_id else None

    def ensure(self, record: Scope, *, change: ConfigChange, transaction: Transaction | None = None) -> Scope:
        self.mints.append((record, change))
        self.units.append(transaction)
        return record

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


def _as_write_scopes(fake: _FakeScopeRepo) -> IWriteScopeRepository:
    return cast(IWriteScopeRepository, fake)


@dataclass
class _FakeRoutineScopeRepo:
    """A plain in-memory ``(routine_id, scope_slug)`` set the routine fake's writes move; each link or unlink
    records its change."""

    linked: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])
    changes: list[tuple[int, ConfigChange]] = field(default_factory=list[tuple[int, ConfigChange]])

    def list_scopes(self, routine_id: str) -> list[str]:
        return sorted(slug for rid, slug in self.linked if rid == routine_id)


def _as_read_routine_scopes(fake: _FakeRoutineScopeRepo) -> IReadRoutineScopeRepository:
    return cast(IReadRoutineScopeRepository, fake)


@dataclass
class _FakeRoutineRepo:
    """Stores routines in memory; each write records its change and links the default into ``joins`` — the
    one-transaction shape of the real store; link and unlink move ``joins`` and record there."""

    joins: _FakeRoutineScopeRepo = field(default_factory=_FakeRoutineScopeRepo)
    by_id: dict[str, Routine] = field(default_factory=dict[str, Routine])
    by_slug: dict[str, Routine] = field(default_factory=dict[str, Routine])
    changes: list[ConfigChange] = field(default_factory=list[ConfigChange])
    updates: list[int] = field(default_factory=list[int])
    recorded: list[tuple[str, bool, int, str]] = field(default_factory=list[tuple[str, bool, int, str]])
    units: list[Transaction | None] = field(default_factory=list[Transaction | None])

    def get(self, routine_id: str) -> Routine | None:
        return self.by_id.get(routine_id)

    def get_by_slug(self, project_id: str, slug: str) -> Routine | None:
        routine = self.by_slug.get(slug)
        return routine if routine is not None and routine.project_id == project_id else None

    def _write(self, routine: Routine, change: ConfigChange) -> Routine:
        self.by_id[routine.routine_id] = routine
        self.by_slug[routine.slug] = routine
        self.joins.linked.add((routine.routine_id, routine.default_scope_slug))
        self.changes.append(change)
        return routine

    def create(
        self,
        routine: Routine,
        *,
        change: ConfigChange,
        transaction: Transaction | None = None,
    ) -> Routine:
        self.units.append(transaction)
        return self._write(routine, change)

    def update(
        self,
        routine: Routine,
        *,
        from_revision: int,
        change: ConfigChange,
        transaction: Transaction | None = None,
    ) -> Routine:
        self.updates.append(from_revision)
        self.units.append(transaction)
        return self._write(routine, change)

    def link(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        self.joins.linked.add((routine.routine_id, scope_slug))
        self.joins.changes.append((from_revision, change))
        return routine

    def unlink(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        self.joins.linked.discard((routine.routine_id, scope_slug))
        self.joins.changes.append((from_revision, change))
        return routine

    def naming_urgency(self, urgency_id: UrgencyId, *, transaction: Transaction) -> list[Routine]:
        return [r for r in self.by_id.values() if r.default_urgency_id == urgency_id]

    def clear_default_urgency(
        self,
        routine: Routine,
        *,
        from_revision: int,
        urgency_id: UrgencyId,
        change: ConfigChange,
        transaction: Transaction,
    ) -> bool:
        self.updates.append(from_revision)
        self._write(routine, change)
        return True

    def record_lifecycle(
        self, routine: Routine, *, retired: bool, from_revision: int, at: datetime, by: str, change: ConfigChange
    ) -> Routine:
        self.recorded.append((routine.routine_id, retired, from_revision, by))
        self.changes.append(change)
        return routine


def _as_write_routines(fake: _FakeRoutineRepo) -> IWriteRoutineRepository:
    return cast(IWriteRoutineRepository, fake)


_URGENT = UrgencyId("urg_urgent")


@dataclass
class _FakeUrgencies:
    """The tenant's urgencies by slug; ``retire_under_lock`` names one a retire lands on before the read under its
    lock."""

    held: dict[str, Urgency] = field(default_factory=dict[str, Urgency])
    retire_under_lock: str | None = None

    def get(self, urgency_id: UrgencyId, *, transaction: Transaction | None = None) -> Urgency | None:
        found = next((u for u in self.held.values() if u.urgency_id == urgency_id), None)
        if found is not None and transaction is not None and found.slug == self.retire_under_lock:
            return replace(found, retired=True)
        return found

    def get_by_slug(self, slug: str, *, transaction: Transaction | None = None) -> Urgency | None:
        return self.held.get(slug)

    def list_all(self, *, transaction: Transaction | None = None) -> list[Urgency]:
        return [
            replace(u, retired=True) if transaction is not None and u.slug == self.retire_under_lock else u
            for u in self.held.values()
        ]


@dataclass
class _FakeUnit:
    keys: list[LockKey] = field(default_factory=list[LockKey])

    def lock_set(
        self, *, chunks: Sequence[str] = (), keys: Sequence[LockKey] = (), hub: Sequence[HubLock] = ()
    ) -> _FakeUnit:
        self.keys.extend(keys)
        return self


@dataclass
class _FakeTransactions:
    opened: list[_FakeUnit] = field(default_factory=list[_FakeUnit])

    @contextmanager
    def begin(self) -> Generator[_FakeUnit, None, None]:
        unit = _FakeUnit()
        self.opened.append(unit)
        yield unit


def _authoring(
    *,
    graphs: _FakeGraphs | None = None,
    scopes: _FakeScopeRepo | None = None,
    urgencies: _FakeUrgencies | None = None,
    transactions: _FakeTransactions | None = None,
) -> tuple[RoutineAuthoring, _FakeRoutineRepo, _FakeScopeRepo, _FakeRoutineScopeRepo]:
    clock = FixedClock(instant=_T0)
    routines = _FakeRoutineRepo()
    scopes = scopes or _FakeScopeRepo()
    units = cast(IHubTransactions, transactions or _FakeTransactions())
    authoring = RoutineAuthoring(
        routines=_as_write_routines(routines),
        graphs=_as_read_graphs(graphs or _FakeGraphs()),
        scopes=_as_write_scopes(scopes),
        scope_registry=ScopeRegistry(scopes=_as_write_scopes(scopes), clock=clock),
        urgencies=UrgencyReferences(
            urgencies=cast(IReadUrgencyRepository, urgencies or _FakeUrgencies()),
            transactions=units,
        ),
        transactions=units,
        clock=clock,
    )
    return authoring, routines, scopes, routines.joins


def _stored_default() -> _FakeScopeRepo:
    """A scope repository already holding the default scope ``_create`` names, so a create mints nothing."""
    stored = Scope(scope_id="scp_blizzard", slug="blizzard", description="", created_at=_T0, project_id=_PROJECT)
    return _FakeScopeRepo(stored={"blizzard": stored})


def _create(authoring: RoutineAuthoring, **overrides: Any) -> Routine:
    fields: dict[str, Any] = {
        "name": "nightly",
        "graph_name": "alpha",
        "default_scope_slug": ScopeSlug.parse("blizzard"),
        "ctx": _CTX,
        "project": _project(),
    }
    fields.update(overrides)
    return authoring.create(**fields)


def test_create_mints_an_rtn_prefixed_id() -> None:
    authoring, _, _, _ = _authoring()

    routine = _create(authoring)

    assert routine.routine_id.startswith("rtn_")
    assert routine.name == "nightly"


def test_create_with_only_a_name_takes_the_name_as_its_slug() -> None:
    authoring, routines, _, _ = _authoring()

    routine = _create(authoring)

    assert (routine.slug, routine.name) == ("nightly", "nightly")
    assert routines.changes[-1].record_key == "nightly"


def test_create_with_a_slug_and_a_name_keeps_each() -> None:
    authoring, routines, _, _ = _authoring()

    routine = _create(authoring, slug="nightly", name="Nightly Sweep")

    assert (routine.slug, routine.name) == ("nightly", "Nightly Sweep")
    assert routines.changes[-1].record_key == "nightly"
    assert FieldChange("name", None, "Nightly Sweep") in routines.changes[-1].diff


def test_two_creates_in_one_project_may_share_a_display_name() -> None:
    authoring, _, _, _ = _authoring()

    first = _create(authoring, slug="first", name="Nightly")
    second = _create(authoring, slug="second", name="Nightly")

    assert (first.slug, second.slug) == ("first", "second")
    assert first.name == second.name == "Nightly"
    assert first.routine_id != second.routine_id


@pytest.mark.parametrize(
    ("slug", "name", "handle"),
    [("s", None, "s"), (None, "n", "n"), ("s", "n", "s")],
)
def test_the_stated_handle_is_the_slug_else_the_name(slug: str | None, name: str | None, handle: str) -> None:
    assert stated_handle(slug, name) == handle


def test_stating_neither_handle_is_refused_naming_the_slug() -> None:
    with pytest.raises(ConfigFieldError) as refused:
        stated_handle(None, None)
    assert refused.value.field == "slug"
    with pytest.raises(ConfigFieldError):
        resolved_handle(None, None)


def test_resolved_handle_refuses_a_stated_slug_with_a_final_newline() -> None:
    with pytest.raises(RoutineSlugError):
        resolved_handle("nightly\n", None)


def test_resolved_handle_fills_the_missing_one_from_the_other() -> None:
    assert resolved_handle("s", None) == ("s", "s")
    assert resolved_handle(None, "n") == ("n", "n")
    assert resolved_handle("s", "n") == ("s", "n")


def test_create_with_only_a_slug_takes_the_slug_as_its_name() -> None:
    authoring, _, _, _ = _authoring()

    routine = _create(authoring, slug="nightly", name=None)

    assert (routine.slug, routine.name) == ("nightly", "nightly")


def test_create_stating_a_malformed_slug_is_refused_naming_it() -> None:
    authoring, routines, scopes, _ = _authoring()

    with pytest.raises(RoutineSlugError, match="Bad Slug"):
        _create(authoring, slug="Bad Slug")
    assert routines.by_id == {}
    assert scopes.mints == []


def test_create_with_only_a_name_does_not_shape_check_the_slug_it_takes() -> None:
    authoring, _, _, _ = _authoring()

    routine = _create(authoring, name="Arch Sweep")

    assert (routine.slug, routine.name) == ("Arch Sweep", "Arch Sweep")


def test_create_writes_revision_one_and_a_create_change_keyed_on_the_slug() -> None:
    authoring, routines, _, _ = _authoring()

    routine = _create(authoring, default_effort="high")

    [change] = routines.changes
    assert routine.revision == 1
    assert (change.record_kind, change.record_key, change.revision, change.op) == (
        RecordKind.ROUTINE,
        "nightly",
        1,
        ChangeOp.CREATE,
    )
    assert FieldChange("default_effort", None, "high") in change.diff
    assert (change.actor, change.door) == ("usr_1", Door.CLI)


def test_create_naming_an_existing_slug_is_refused() -> None:
    authoring, _, _, _ = _authoring()
    _create(authoring)

    with pytest.raises(RoutineSlugTakenError, match="nightly"):
        _create(authoring)


def test_create_naming_an_unresolved_graph_is_refused_naming_it() -> None:
    authoring, _, _, _ = _authoring(graphs=_FakeGraphs(resolvable={}))

    with pytest.raises(RoutineGraphUnresolvedError, match="alpha"):
        _create(authoring)


def test_create_naming_an_unseen_default_scope_mints_it_in_the_same_write() -> None:
    authoring, _, scopes, _ = _authoring()

    routine = _create(authoring)

    [(scope, change)] = scopes.mints
    assert (scope.slug, change.record_kind, change.op) == ("blizzard", RecordKind.SCOPE, ChangeOp.CREATE)
    assert routine.default_scope_slug == "blizzard"


def test_create_minting_its_default_scope_lands_the_mint_and_the_routine_in_one_unlocked_unit() -> None:
    transactions = _FakeTransactions()
    authoring, routines, scopes, _ = _authoring(transactions=transactions)

    _create(authoring)

    [unit] = transactions.opened
    assert unit.keys == []
    assert scopes.units == [unit]
    assert routines.units == [unit]


def test_create_minting_its_default_scope_and_naming_an_urgency_lands_both_in_the_urgencys_unit() -> None:
    transactions = _FakeTransactions()
    authoring, routines, scopes, _ = _authoring(
        urgencies=_FakeUrgencies({"urgent": urgency("urgent")}), transactions=transactions
    )

    _create(authoring, default_urgency=urgency("urgent"))

    [unit] = transactions.opened
    assert unit.keys == [urgency_lock(_URGENT)]
    assert scopes.units == [unit]
    assert routines.units == [unit]


def test_create_neither_minting_nor_naming_an_urgency_opens_no_unit() -> None:
    transactions = _FakeTransactions()
    authoring, routines, scopes, _ = _authoring(transactions=transactions, scopes=_stored_default())

    _create(authoring)

    assert transactions.opened == []
    assert scopes.mints == []
    assert routines.units == [None]


def test_edit_minting_a_new_default_scope_lands_the_mint_and_the_update_in_one_unit() -> None:
    transactions = _FakeTransactions()
    authoring, routines, scopes, _ = _authoring(transactions=transactions, scopes=_stored_default())
    routine = _create(authoring)

    authoring.edit(routine, RoutineEdit(default_scope_slug=ScopeSlug.parse("other")), _CTX)

    [unit] = transactions.opened
    assert [scope.slug for scope, _ in scopes.mints] == ["other"]
    assert scopes.units == [unit]
    assert routines.units[-1] is unit


def test_create_naming_a_stored_default_scope_mints_nothing() -> None:
    stored = Scope(scope_id="scp_blizzard", slug="blizzard", description="", created_at=_T0, project_id=_PROJECT)
    authoring, _, scopes, _ = _authoring(scopes=_FakeScopeRepo(stored={"blizzard": stored}))

    _create(authoring)

    assert scopes.mints == []


def test_create_naming_an_unseen_default_scope_mints_it_with_a_blank_description() -> None:
    authoring, _, scopes, _ = _authoring()

    _create(authoring)

    [(scope, _)] = scopes.mints
    assert scope.description == ""


def test_create_with_a_retired_default_scope_is_not_refused_and_mints_nothing() -> None:
    retired = Scope(
        scope_id="scp_blizzard", slug="blizzard", description="", created_at=_T0, project_id=_PROJECT, retired=True
    )
    authoring, _, scopes, _ = _authoring(scopes=_FakeScopeRepo(stored={"blizzard": retired}))

    routine = _create(authoring)

    assert routine.default_scope_slug == "blizzard"
    assert scopes.mints == []


def test_edit_to_a_retired_default_scope_is_not_refused_and_mints_nothing() -> None:
    retired = Scope(
        scope_id="scp_other", slug="other", description="", created_at=_T0, project_id=_PROJECT, retired=True
    )
    authoring, _, scopes, _ = _authoring(scopes=_FakeScopeRepo(stored={"other": retired}))
    routine = _create(authoring)

    edited = authoring.edit(routine, RoutineEdit(default_scope_slug=ScopeSlug.parse("other")), _CTX)

    assert edited.default_scope_slug == "other"
    assert [scope.slug for scope, _ in scopes.mints] == ["blizzard"]


def test_create_with_no_harnesses_preference_mints_empty() -> None:
    authoring, _, _, _ = _authoring()

    assert _create(authoring).default_harnesses == []


def test_create_carries_a_harnesses_preference() -> None:
    authoring, _, _, _ = _authoring()

    routine = _create(authoring, default_harnesses=["claude_code", "codex"])

    assert routine.default_harnesses == ["claude_code", "codex"]


@pytest.mark.parametrize("entries", [[" "], ["claude_code", " claude_code "]])
def test_create_refuses_invalid_harnesses_before_minting_scope(entries: list[str]) -> None:
    authoring, routines, scopes, _ = _authoring()

    with pytest.raises(InvalidHarnesses):
        _create(authoring, default_harnesses=entries)

    assert routines.by_id == {}
    assert scopes.mints == []


def test_create_normalizes_harnesses() -> None:
    authoring, _, _, _ = _authoring()

    routine = _create(authoring, default_harnesses=[" claude_code ", "codex"])

    assert routine.default_harnesses == ["claude_code", "codex"]


# --- The sparse edit ------------------------------------------------------------


def test_edit_naming_a_different_slug_is_refused_naming_the_current_one() -> None:
    authoring, routines, _, _ = _authoring()
    routine = _create(authoring)

    with pytest.raises(RoutineSlugImmutableError, match="nightly"):
        authoring.edit(routine, RoutineEdit(slug="renamed"), _CTX)
    assert routines.updates == []


def test_edit_restating_the_slug_and_name_alone_writes_nothing() -> None:
    authoring, routines, _, _ = _authoring()
    routine = _create(authoring)

    assert authoring.edit(routine, RoutineEdit(slug="nightly", name="nightly"), _CTX) is routine
    assert routines.updates == []


def test_edit_changing_the_name_is_recorded_first_in_the_change_row() -> None:
    authoring, routines, _, _ = _authoring()
    routine = _create(authoring)

    edited = authoring.edit(routine, RoutineEdit(name="Nightly Sweep", default_effort="high"), _CTX)

    assert (edited.slug, edited.name, edited.revision) == ("nightly", "Nightly Sweep", 2)
    change = routines.changes[-1]
    assert (change.record_key, change.op) == ("nightly", ChangeOp.EDIT)
    assert change.diff == (
        FieldChange("name", "nightly", "Nightly Sweep"),
        FieldChange("default_effort", None, "high"),
    )


def test_edit_of_one_field_leaves_the_others_and_moves_the_revision_by_one() -> None:
    authoring, routines, _, _ = _authoring()
    routine = _create(authoring, default_model=["blizzard:advanced"])

    edited = authoring.edit(routine, RoutineEdit(default_effort="high"), _CTX)

    assert (edited.default_effort, edited.default_model, edited.graph_name) == ("high", ["blizzard:advanced"], "alpha")
    assert edited.revision == 2
    assert routines.updates == [1]
    assert routines.changes[-1].diff == (FieldChange("default_effort", None, "high"),)


def test_edit_of_the_full_payload_sets_every_field() -> None:
    authoring, _, _, _ = _authoring(graphs=_FakeGraphs(resolvable={"alpha": _GRAPH, "beta": _GRAPH}))
    routine = _create(authoring)

    edited = authoring.edit(
        routine,
        RoutineEdit(
            slug="nightly",
            name="Nightly",
            graph_name="beta",
            default_scope_slug=ScopeSlug.parse("other"),
            default_model=["blizzard:advanced"],
            default_effort="high",
            default_harnesses=["claude_code"],
        ),
        _CTX,
    )

    assert (edited.slug, edited.name) == ("nightly", "Nightly")
    assert edited.graph_name == "beta"
    assert edited.default_scope_slug == "other"
    assert edited.default_model == ["blizzard:advanced"]
    assert edited.default_effort == "high"
    assert edited.default_harnesses == ["claude_code"]


def test_edit_clears_default_effort_with_null() -> None:
    authoring, _, _, _ = _authoring()
    routine = _create(authoring, default_effort="high")

    assert authoring.edit(routine, RoutineEdit(default_effort=None), _CTX).default_effort is None


def test_edit_setting_a_default_urgency_lands_its_id_under_that_urgencys_lock() -> None:
    transactions = _FakeTransactions()
    authoring, routines, _, _ = _authoring(
        urgencies=_FakeUrgencies({"urgent": urgency("urgent")}),
        transactions=transactions,
        scopes=_stored_default(),
    )
    routine = _create(authoring)

    edited = authoring.edit(routine, RoutineEdit(default_urgency_id=_URGENT), _CTX)

    assert (edited.default_urgency_id, edited.revision) == (_URGENT, 2)
    assert routines.changes[-1].diff == (FieldChange("default_urgency_id", None, _URGENT),)
    assert [unit.keys for unit in transactions.opened] == [[urgency_lock(UrgencyId("urg_urgent"))]]
    assert routines.units[-1] is transactions.opened[0]


def test_edit_clearing_the_default_urgency_with_null_opens_no_unit() -> None:
    transactions = _FakeTransactions()
    authoring, routines, _, _ = _authoring(
        urgencies=_FakeUrgencies({"urgent": urgency("urgent")}),
        transactions=transactions,
        scopes=_stored_default(),
    )
    routine = _create(authoring, default_urgency=urgency("urgent"))

    edited = authoring.edit(routine, RoutineEdit(default_urgency_id=None), _CTX)

    assert edited.default_urgency_id is None
    assert routines.changes[-1].diff == (FieldChange("default_urgency_id", _URGENT, None),)
    assert len(transactions.opened) == 1
    assert routines.units[-1] is None


def test_edit_restating_the_default_urgency_writes_nothing() -> None:
    authoring, routines, _, _ = _authoring(urgencies=_FakeUrgencies({"urgent": urgency("urgent")}))
    routine = _create(authoring, default_urgency=urgency("urgent"))

    assert authoring.edit(routine, RoutineEdit(default_urgency_id=_URGENT), _CTX) is routine
    assert routines.updates == []


def test_an_edit_leaving_a_retired_default_urgency_takes_no_urgency_lock_and_leaves_the_revision_to_guard() -> None:
    transactions = _FakeTransactions()
    urgencies = _FakeUrgencies({"urgent": urgency("urgent")}, retire_under_lock="urgent")
    authoring, routines, _, _ = _authoring(urgencies=urgencies, transactions=transactions)
    routine = replace(_create(authoring), default_urgency_id=_URGENT)
    opened = len(transactions.opened)

    edited = authoring.edit(routine, RoutineEdit(name="renamed"), _CTX)

    assert (edited.name, edited.default_urgency_id) == ("renamed", _URGENT)
    assert len(transactions.opened) == opened
    assert routines.updates == [routine.revision]


@pytest.mark.parametrize(
    ("held", "refusal"),
    [({}, UrgencyUnknown), ({"urgent": urgency("urgent", retired=True)}, UrgencyRetired)],
)
def test_edit_naming_an_unknown_or_retired_urgency_is_refused_naming_the_field(
    held: dict[str, Urgency], refusal: type[ConfigFieldError]
) -> None:
    authoring, routines, _, _ = _authoring(urgencies=_FakeUrgencies(held))
    routine = _create(authoring)

    with pytest.raises(refusal) as exc_info:
        authoring.edit(routine, RoutineEdit(default_urgency_id=_URGENT), _CTX)
    assert exc_info.value.field == "default_urgency"
    assert routines.updates == []


def test_edit_naming_an_urgency_retired_before_its_lock_is_taken_is_refused_under_the_lock() -> None:
    urgencies = _FakeUrgencies({"urgent": urgency("urgent")}, retire_under_lock="urgent")
    authoring, routines, _, _ = _authoring(urgencies=urgencies)
    routine = _create(authoring)

    with pytest.raises(UrgencyRetired):
        authoring.edit(routine, RoutineEdit(default_urgency_id=_URGENT), _CTX)
    assert routines.updates == []


def test_a_retire_clears_each_routine_default_naming_it_with_its_own_revision_and_change() -> None:
    authoring, routines, _, _ = _authoring(urgencies=_FakeUrgencies({"urgent": urgency("urgent")}))
    named = _create(authoring, slug="named", default_urgency=urgency("urgent"))
    other = _create(authoring, slug="other")
    clearing = RoutineUrgencyClearing(routines=_as_write_routines(routines))

    clearing.clear(urgency("urgent"), _CTX, at=_T0, transaction=cast(Transaction, _FakeUnit()))

    cleared = routines.by_id[named.routine_id]
    assert (cleared.default_urgency_id, cleared.revision) == (None, 2)
    assert routines.changes[-1].record_key == "named"
    assert routines.changes[-1].diff == (FieldChange("default_urgency_id", _URGENT, None),)
    assert routines.by_id[other.routine_id].revision == 1


@pytest.mark.parametrize("name", ["name", "graph_name", "default_scope_slug", "default_model", "default_harnesses"])
def test_edit_refuses_null_on_a_required_field_naming_it(name: str) -> None:
    authoring, _, _, _ = _authoring()
    routine = _create(authoring)

    with pytest.raises(ConfigFieldError) as exc_info:
        authoring.edit(routine, RoutineEdit(**{name: None}), _CTX)
    assert exc_info.value.field == name


def test_edit_with_a_stale_if_match_is_refused_naming_the_current_revision() -> None:
    authoring, _, _, _ = _authoring()
    routine = _create(authoring)

    with pytest.raises(ConfigRevisionConflict) as exc_info:
        authoring.edit(routine, RoutineEdit(default_effort="high"), _CTX, if_match=7)
    assert exc_info.value.current == 1


@pytest.mark.parametrize("entries", [["  "], ["codex", " codex "]])
def test_edit_refuses_invalid_harnesses_before_minting_scope(entries: list[str]) -> None:
    authoring, routines, scopes, _ = _authoring()
    routine = _create(authoring)

    with pytest.raises(InvalidHarnesses):
        authoring.edit(
            routine, RoutineEdit(default_scope_slug=ScopeSlug.parse("other"), default_harnesses=entries), _CTX
        )

    assert routines.updates == []
    assert [scope.slug for scope, _ in scopes.mints] == ["blizzard"]


def test_edit_naming_an_unresolved_graph_is_refused_naming_it() -> None:
    authoring, _, _, _ = _authoring()
    routine = _create(authoring)

    with pytest.raises(RoutineGraphUnresolvedError, match="ghost"):
        authoring.edit(routine, RoutineEdit(graph_name="ghost"), _CTX)


def test_edit_restating_a_since_retired_graph_writes_the_other_fields() -> None:
    graphs = _FakeGraphs()
    authoring, _, _, _ = _authoring(graphs=graphs)
    routine = _create(authoring)
    graphs.resolvable.clear()

    edited = authoring.edit(routine, RoutineEdit(graph_name="alpha", default_effort="high"), _CTX)

    assert (edited.default_effort, edited.revision) == ("high", routine.revision + 1)


def test_the_graph_check_refuses_a_create_or_a_change_to_an_unresolved_name_only() -> None:
    def never(_: str) -> bool:
        raise AssertionError("an unchanged name must not be resolved")

    with pytest.raises(RoutineGraphUnresolvedError, match="ghost"):
        require_graph_change_resolves(None, "ghost", lambda _: False)
    with pytest.raises(RoutineGraphUnresolvedError, match="ghost"):
        require_graph_change_resolves("alpha", "ghost", lambda _: False)
    require_graph_change_resolves(None, "alpha", lambda _: True)
    require_graph_change_resolves("alpha", "alpha", never)


def test_edit_without_a_graph_skips_graph_resolution() -> None:
    graphs = _FakeGraphs()
    authoring, _, _, _ = _authoring(graphs=graphs)
    routine = _create(authoring)
    graphs.resolvable.clear()

    assert authoring.edit(routine, RoutineEdit(default_effort="high"), _CTX).default_effort == "high"


# --- The routine_scopes join invariant ----------------------------


def test_create_links_the_default_scope_into_the_routines_own_set() -> None:
    authoring, _, _, routine_scopes = _authoring()

    routine = _create(authoring)

    assert routine_scopes.list_scopes(routine.routine_id) == ["blizzard"]


def test_edit_links_the_new_default_scope_but_does_not_unlink_the_old_one() -> None:
    authoring, _, scopes, routine_scopes = _authoring()
    routine = _create(authoring)

    edited = authoring.edit(routine, RoutineEdit(default_scope_slug=ScopeSlug.parse("other")), _CTX)

    assert edited.default_scope_slug == "other"
    assert routine_scopes.list_scopes(routine.routine_id) == ["blizzard", "other"]
    assert [scope.slug for scope, _ in scopes.mints] == ["blizzard", "other"]


class _RoutineFields(TypedDict, total=False):
    revision: int
    retired: bool


def _routine(**overrides: Unpack[_RoutineFields]) -> Routine:
    return Routine(
        routine_id="rtn_1",
        slug="nightly",
        name="nightly",
        graph_name="alpha",
        default_scope_slug="blizzard",
        created_at=_T0,
        project_id=_PROJECT,
        **overrides,
    )


def test_scope_set_diff_is_sorted_deduplicated_and_attributed_even_when_retired() -> None:
    routine = _routine(revision=3, retired=True)
    assert routine.with_scopes(["z", "a", "a"], ["a", "z"], _CTX, if_match=3, at=_T0) is None
    with pytest.raises(ConfigRevisionConflict, match="routine nightly is at revision 3"):
        routine.with_scopes(["a"], ["a"], _CTX, if_match=2, at=_T0)
    result = routine.with_scopes(["z", "a", "a"], ["b", "a", "b"], _CTX, if_match=3, at=_T0)
    assert result is not None
    edited, change = result
    assert (edited.revision, edited.retired) == (4, True)
    assert (change.record_kind, change.record_key, change.project_id, change.op) == (
        RecordKind.ROUTINE,
        "nightly",
        _PROJECT,
        ChangeOp.EDIT,
    )
    assert change.diff == (FieldChange("scopes", ["a", "z"], ["a", "b"]),)


class TestRoutineScopeMembership:
    """``RoutineScopeMembership`` (unit tier): link/unlink are routine edits of ``scopes``,
    a no-op writes nothing, and unlink refuses a routine's own default scope."""

    def _scope(self, slug: str) -> Scope:
        return Scope(scope_id=f"scp_{slug}", slug=slug, description="", created_at=_T0, project_id=_PROJECT)

    def _membership(self, repo: _FakeRoutineScopeRepo) -> RoutineScopeMembership:
        return RoutineScopeMembership(
            routines=_as_write_routines(_FakeRoutineRepo(joins=repo)),
            routine_scopes=_as_read_routine_scopes(repo),
            clock=FixedClock(instant=_T0),
        )

    def test_link_is_an_edit_of_scopes_moving_the_revision(self) -> None:
        repo = _FakeRoutineScopeRepo(linked={("rtn_1", "blizzard")})

        linked = self._membership(repo).link(_routine(revision=2), self._scope("other"), _CTX)

        assert repo.list_scopes("rtn_1") == ["blizzard", "other"]
        [(from_revision, change)] = repo.changes
        assert (linked.revision, from_revision, change.op, change.record_key) == (3, 2, ChangeOp.EDIT, "nightly")
        assert change.diff == (FieldChange("scopes", ["blizzard"], ["blizzard", "other"]),)

    def test_link_of_a_linked_scope_writes_nothing(self) -> None:
        repo = _FakeRoutineScopeRepo(linked={("rtn_1", "other")})

        self._membership(repo).link(_routine(), self._scope("other"), _CTX)

        assert repo.changes == []

    def test_unlink_removes_the_scope(self) -> None:
        repo = _FakeRoutineScopeRepo(linked={("rtn_1", "other")})

        self._membership(repo).unlink(_routine(), self._scope("other"), _CTX)

        assert repo.list_scopes("rtn_1") == []
        assert repo.changes[0][1].diff == (FieldChange("scopes", ["other"], []),)

    def test_unlink_of_an_unlinked_scope_writes_nothing(self) -> None:
        repo = _FakeRoutineScopeRepo()

        self._membership(repo).unlink(_routine(), self._scope("other"), _CTX)

        assert repo.changes == []

    def test_link_with_a_stale_if_match_is_refused(self) -> None:
        repo = _FakeRoutineScopeRepo()

        with pytest.raises(ConfigRevisionConflict):
            self._membership(repo).link(_routine(), self._scope("other"), _CTX, if_match=5)

    def test_unlink_the_routines_own_default_scope_is_refused(self) -> None:
        repo = _FakeRoutineScopeRepo(linked={("rtn_1", "blizzard")})

        with pytest.raises(RoutineDefaultScopeUnlinkError, match="blizzard"):
            self._membership(repo).unlink(_routine(), self._scope("blizzard"), _CTX)

        assert repo.list_scopes("rtn_1") == ["blizzard"]


# --- RoutineLifecycle (unit tier) — the ScopeLifecycle shape ------------


def test_lifecycle_retire_records_the_fact_by_and_the_change_actor() -> None:
    repo = _FakeRoutineRepo()
    lifecycle = RoutineLifecycle(routines=_as_write_routines(repo), clock=FixedClock(instant=_T0))

    retired = lifecycle.retire(_routine(), _CTX, by="operator")

    assert repo.recorded == [("rtn_1", True, 1, "operator")]
    assert (retired.retired, retired.revision) == (True, 2)
    [change] = repo.changes
    assert (change.actor, change.op, change.diff) == ("usr_1", ChangeOp.RETIRE, (FieldChange("retired", False, True),))


def test_lifecycle_enable_records_a_retired_false_fact() -> None:
    repo = _FakeRoutineRepo()
    lifecycle = RoutineLifecycle(routines=_as_write_routines(repo), clock=FixedClock(instant=_T0))

    lifecycle.enable(_routine(retired=True), _CTX, by="operator")

    assert repo.recorded == [("rtn_1", False, 1, "operator")]


@pytest.mark.parametrize("retired", [True, False])
def test_lifecycle_verb_toward_where_the_routine_stands_writes_nothing(retired: bool) -> None:
    repo = _FakeRoutineRepo()
    lifecycle = RoutineLifecycle(routines=_as_write_routines(repo), clock=FixedClock(instant=_T0))
    verb = lifecycle.retire if retired else lifecycle.enable

    verb(_routine(retired=retired), _CTX, by="operator")

    assert repo.recorded == []
    assert repo.changes == []
