"""``RunService``/``compose_charge``: mint and ingest a
hub work item from a routine over fake repositories — only the members each
method actually touches are live (``bzh:domain-core``, the ``tests/unit/hub/domain/garden/test_routines.py``
isolation shape)."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.run_mode import RunMode
from winter_fleet.hub.domain.chunk.ingest import IngestConflict
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    HubWorkItem,
    WorkItemAuthor,
    WorkRef,
)
from winter_fleet.hub.domain.chunk.ports.record import IWriteChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import work_ref_lock
from winter_fleet.hub.domain.garden.findings.model import FindingSet, IReadFindingSetRepository
from winter_fleet.hub.domain.garden.routines import (
    IReadRoutineRepository,
    IReadRoutineScopeRepository,
    Routine,
    RoutineGraphUnresolvedError,
)
from winter_fleet.hub.domain.garden.run_context import IWriteRunContextRepository, RunContext
from winter_fleet.hub.domain.garden.runs.run import (
    RoutineRetiredError,
    RunService,
    ScopeNotRelatedError,
    ScopeRetiredError,
    compose_charge,
)
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository, Scope
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.locks import HubLock, LockKey
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.domain.urgency.services import MintAhead, TenantDefault
from winter_fleet.hub.domain.work_items.ports import IWriteWorkItemRepository

_PROJECT = "proj_test"
_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_GRAPH = Graph(graph_id="gr_1", name="default", entry_node_id="nd_1", nodes=[], edges=[], created_at=_T0)
_ROUTINE = Routine(
    routine_id="rtn_1",
    slug="gardening",
    name="gardening",
    graph_name="default",
    default_scope_slug="blizzard",
    created_at=_T0,
    default_model=["opus"],
    default_effort="high",
    project_id=_PROJECT,
)
_DEFAULT_SCOPE = Scope(
    scope_id="scp_blizzard", slug="blizzard", description="the hub itself", created_at=_T0, project_id=_PROJECT
)


@dataclass
class _FakeGraphs:
    resolvable: dict[str, Graph] = field(default_factory=lambda: {"default": _GRAPH})

    def get_enabled_by_name(self, name: str) -> Graph | None:
        return self.resolvable.get(name)

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeRoutines:
    retired: set[str] = field(default_factory=set[str])

    def is_retired(self, routine_id: str) -> bool:
        return routine_id in self.retired

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeScopes:
    scopes: dict[str, Scope] = field(default_factory=lambda: {"blizzard": _DEFAULT_SCOPE})
    retired: set[str] = field(default_factory=set[str])

    def get(self, project_id: str, slug: str) -> Scope | None:
        scope = self.scopes.get(slug)
        return scope if scope is not None and scope.project_id == project_id else None

    def list_all(self, project_id: str | None = None) -> list[Scope]:
        return [s for s in self.scopes.values() if project_id is None or s.project_id == project_id]

    def is_retired(self, project_id: str, slug: str) -> bool:
        return slug in self.retired

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeRoutineScopes:
    """A routine's own related set — defaults to just the fixture
    routine's own default scope, the one member every routine always carries."""

    related: list[str] = field(default_factory=lambda: ["blizzard"])

    def list_scopes(self, routine_id: str) -> list[str]:
        return self.related

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeFindingSets:
    newest: dict[tuple[str, str], FindingSet] = field(default_factory=dict[tuple[str, str], FindingSet])

    def newest_for_routine_scope(self, project_id: str, routine_name: str, scope_slug: str) -> FindingSet | None:
        found = self.newest.get((routine_name, scope_slug))
        return found if found is not None and found.project_id == project_id else None

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeChunks:
    ready: list[Chunk] = field(default_factory=list[Chunk])
    positions: dict[str, float] = field(default_factory=dict[str, float])
    promoted_ats_by_chunk: dict[str, datetime] = field(default_factory=dict[str, datetime])
    live_holder: str | None = None

    def list_ready(self, *, statuses: dict[str, ChunkStatus]) -> list[Chunk]:
        return self.ready

    def queue_positions(self, chunk_ids: Sequence[str]) -> dict[str, float]:
        return self.positions

    def promoted_ats(self, chunk_ids: Sequence[str]) -> dict[str, datetime]:
        return self.promoted_ats_by_chunk

    def find_live_holder(self, pointer: WorkRef) -> str | None:
        return self.live_holder

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeItems:
    next_ref: int = 1
    calls: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def allocate_ref(self, source: str) -> str:
        ref = str(self.next_ref)
        self.next_ref += 1
        return ref

    def create(self, **kwargs: Any) -> HubWorkItem:
        self.calls.append(kwargs)
        record = HubWorkItem(
            work_item_id="wi_1",
            source=kwargs["pointer"].source,
            ref=kwargs["pointer"].ref,
            title=kwargs["title"],
            body=kwargs["body"],
            author=kwargs["author"],
            stated_priority=None,
            created_at=kwargs["at"],
            edited_at=kwargs["at"],
            routine_name=kwargs["routine_name"],
            scope_slug=kwargs["scope_slug"],
            run_mode=kwargs["run_mode"],
        )
        return record

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeRunWrites:
    """The run mint's chunk and run-context writes, each recorded with the unit it joined."""

    chunks: list[tuple[Chunk, object]] = field(default_factory=list[tuple[Chunk, object]])
    contexts: list[tuple[str, RunContext, object]] = field(default_factory=list[tuple[str, RunContext, object]])

    def mint(self, chunk: Chunk, *, transaction: object) -> None:
        self.chunks.append((chunk, transaction))

    def record(self, work_item_id: str, context: RunContext, *, transaction: object = None) -> None:
        self.contexts.append((work_item_id, context, transaction))

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


_DEFAULT_URGENCY = UrgencyId("urg_standard")


@dataclass
class _Urgency:
    urgency_id: UrgencyId


class _FakeUnit:
    """A unit that records the keys it declared and hands itself back as the locked unit."""

    def __init__(self) -> None:
        self.keys: list[LockKey] = []

    def lock_set(
        self, *, chunks: Sequence[str] = (), keys: Sequence[LockKey] = (), hub: Sequence[HubLock] = ()
    ) -> _FakeUnit:
        self.keys.extend(keys)
        return self


@dataclass
class _FakeTransactions:
    units: list[_FakeUnit] = field(default_factory=list[_FakeUnit])

    @contextmanager
    def begin(self) -> Generator[_FakeUnit, None, None]:
        unit = _FakeUnit()
        self.units.append(unit)
        yield unit


class _FakeDefault:
    """The tenant's default urgency: its locks named before the unit, the urgency read under them."""

    def ahead(self, **_: object) -> MintAhead:
        return MintAhead(default_id=_DEFAULT_URGENCY)

    def resolve(self, ahead: MintAhead, transaction: _FakeUnit) -> _Urgency:
        assert set(ahead.lock_keys()) <= set(transaction.keys), "the chain is resolved under its locks"
        return _Urgency(_DEFAULT_URGENCY)


def _service(
    *,
    routines: _FakeRoutines | None = None,
    scopes: _FakeScopes | None = None,
    routine_scopes: _FakeRoutineScopes | None = None,
    graphs: _FakeGraphs | None = None,
    finding_sets: _FakeFindingSets | None = None,
    items: _FakeItems | None = None,
    chunks: _FakeChunks | None = None,
) -> tuple[RunService, _FakeItems, _FakeScopes, _FakeChunks, _FakeRunWrites, _FakeTransactions]:
    clock = FixedClock(instant=_T0)
    routines = routines or _FakeRoutines()
    scopes = scopes or _FakeScopes()
    routine_scopes = routine_scopes or _FakeRoutineScopes()
    graphs = graphs or _FakeGraphs()
    finding_sets = finding_sets or _FakeFindingSets()
    items = items or _FakeItems()
    chunks = chunks or _FakeChunks()
    writes = _FakeRunWrites()
    transactions = _FakeTransactions()
    service = RunService(
        routines=cast(IReadRoutineRepository, routines),
        scopes=cast(IReadScopeRepository, scopes),
        routine_scopes=cast(IReadRoutineScopeRepository, routine_scopes),
        graphs=cast(IReadGraphRepository, graphs),
        finding_sets=cast(IReadFindingSetRepository, finding_sets),
        items=cast(IWriteWorkItemRepository, items),
        chunks=cast(IWriteChunkRecordRepository, writes),
        run_contexts=cast(IWriteRunContextRepository, writes),
        work_refs=cast(LiveHolderReads, chunks),
        clock=clock,
        default=cast(TenantDefault, _FakeDefault()),
        transactions=cast(IHubTransactions, transactions),
    )
    return service, items, scopes, chunks, writes, transactions


_AUTHOR = WorkItemAuthor.user("usr_1")


def test_run_retired_routine_is_refused_naming_it() -> None:
    service, *_ = _service(routines=_FakeRoutines(retired={"rtn_1"}))

    with pytest.raises(RoutineRetiredError, match="gardening"):
        service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_refuses_a_retired_routine_before_the_graph_check() -> None:
    """The retire check runs first — a retired routine whose graph is
    also unresolved is refused for being retired, not for the graph."""
    service, *_ = _service(routines=_FakeRoutines(retired={"rtn_1"}), graphs=_FakeGraphs(resolvable={}))

    with pytest.raises(RoutineRetiredError):
        service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)


@dataclass
class _RetiringItems(_FakeItems):
    """Retires the routine from inside the one-act write — a retire landing after
    the check passed and before the mint has committed."""

    routines: _FakeRoutines = field(default_factory=_FakeRoutines)

    def create(self, **kwargs: Any) -> HubWorkItem:
        self.routines.retired.add(_ROUTINE.routine_id)
        return super().create(**kwargs)


def test_a_retire_landing_mid_mint_neither_refuses_nor_unwinds_the_run() -> None:
    """The brake is checked once, up front: a run already past it is in flight and
    completes, and only the next run addressed at the routine is refused."""
    routines = _FakeRoutines()
    items = _RetiringItems(routines=routines)
    service, *_ = _service(routines=routines, items=items)

    result = service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)

    assert result.item.work_item_id == "wi_1"
    assert len(items.calls) == 1
    with pytest.raises(RoutineRetiredError):
        service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_unresolved_graph_raises_naming_it() -> None:
    service, *_ = _service(graphs=_FakeGraphs(resolvable={}))

    with pytest.raises(RoutineGraphUnresolvedError, match="default"):
        service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_retired_default_scope_is_refused() -> None:
    service, *_ = _service(scopes=_FakeScopes(retired={"blizzard"}))

    with pytest.raises(ScopeRetiredError, match="blizzard"):
        service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_retired_override_scope_is_refused() -> None:
    cold = Scope(scope_id="scp_cold", slug="cold", description="", created_at=_T0, project_id=_PROJECT)
    scopes = _FakeScopes(scopes={"blizzard": _DEFAULT_SCOPE, "cold": cold}, retired={"cold"})
    service, *_ = _service(scopes=scopes, routine_scopes=_FakeRoutineScopes(related=["blizzard", "cold"]))

    with pytest.raises(ScopeRetiredError, match="cold"):
        service.run(_ROUTINE, scope=cold, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_refuses_an_override_outside_the_routines_related_set() -> None:
    unrelated = Scope(scope_id="scp_unrelated", slug="unrelated", description="", created_at=_T0, project_id=_PROJECT)
    scopes = _FakeScopes(scopes={"blizzard": _DEFAULT_SCOPE, "unrelated": unrelated})
    service, *_ = _service(scopes=scopes)  # routine_scopes defaults to just ["blizzard"]

    with pytest.raises(ScopeNotRelatedError, match="unrelated"):
        service.run(_ROUTINE, scope=unrelated, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_refuses_a_related_check_before_the_retire_check() -> None:
    """An unrelated, also-retired scope is refused for being unrelated
    — the retire brake never runs against a scope the routine has no set
    membership for at all."""
    unrelated = Scope(scope_id="scp_unrelated", slug="unrelated", description="", created_at=_T0, project_id=_PROJECT)
    scopes = _FakeScopes(scopes={"blizzard": _DEFAULT_SCOPE, "unrelated": unrelated}, retired={"unrelated"})
    service, *_ = _service(scopes=scopes)

    with pytest.raises(ScopeNotRelatedError):
        service.run(_ROUTINE, scope=unrelated, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_delta_with_no_baseline_downgrades_to_full() -> None:
    service, items, *_ = _service()

    result = service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.DELTA, note=None, author=_AUTHOR)

    assert result.effective_mode is RunMode.FULL
    assert result.downgraded is True
    assert items.calls[0]["run_mode"] == "full"


def test_run_delta_with_a_recorded_baseline_stays_delta() -> None:
    baseline = FindingSet(
        project_id=_PROJECT,
        finding_set_id="fins_1",
        artifact_id="art_1",
        chunk_id="ch_prior",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "a1b2c3d"},
        measurement=None,
    )
    service, items, *_ = _service(finding_sets=_FakeFindingSets(newest={("gardening", "blizzard"): baseline}))

    result = service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.DELTA, note=None, author=_AUTHOR)

    assert result.effective_mode is RunMode.DELTA
    assert result.downgraded is False
    assert result.baseline == baseline
    assert items.calls[0]["run_mode"] == "delta"


def test_run_full_mode_never_downgrades_even_with_no_baseline() -> None:
    service, *_ = _service()

    result = service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)

    assert result.effective_mode is RunMode.FULL
    assert result.downgraded is False


def test_run_threads_the_routines_model_and_effort_defaults_onto_the_chunk() -> None:
    service, _, _, _, writes, _ = _service()

    service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)

    chunk, _ = writes.chunks[0]
    assert chunk.default_model == ["opus"]
    assert chunk.default_effort == "high"


def test_run_mints_the_chunk_into_the_routines_own_project() -> None:
    service, items, _, _, writes, _ = _service()

    service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.DELTA, note="first", author=_AUTHOR)

    chunk, _ = writes.chunks[0]
    _, context, _ = writes.contexts[0]
    assert chunk.project_id == _PROJECT == items.calls[0]["project_id"] == context.project_id


def test_run_mints_the_chunk_with_the_default_urgency_read_inside_its_unit() -> None:
    service, items, _, _, writes, _ = _service()

    service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)

    chunk, _ = writes.chunks[0]
    assert chunk.urgency_id == _DEFAULT_URGENCY
    assert items.calls[0]["transaction"] is not None


def test_run_writes_the_item_chunk_and_run_context_in_one_unit_locking_the_pointer() -> None:
    service, items, _, _, writes, transactions = _service()

    result = service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.DELTA, note=None, author=_AUTHOR)

    [unit] = transactions.units
    chunk, chunk_unit = writes.chunks[0]
    [(work_item_id, context, context_unit)] = writes.contexts
    assert items.calls[0]["transaction"] is chunk_unit is context_unit is unit
    assert work_ref_lock(result.item.pointer) in unit.keys
    assert chunk.work_refs == [result.item.pointer]
    assert work_item_id == result.item.work_item_id
    assert context == RunContext(
        routine_name=_ROUTINE.slug, scope_slug=_DEFAULT_SCOPE.slug, mode="full", project_id=_PROJECT
    )


def test_run_raises_ingest_conflict_when_the_freshly_allocated_ref_races_a_live_holder() -> None:
    service, *_ = _service(chunks=_FakeChunks(live_holder="ch_other"))

    with pytest.raises(IngestConflict):
        service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)


def test_run_uses_the_injected_clock_not_the_wall_clock() -> None:
    service, items, *_ = _service()

    service.run(_ROUTINE, scope=_DEFAULT_SCOPE, mode=RunMode.FULL, note=None, author=_AUTHOR)

    assert items.calls[0]["at"] == _T0


# --- compose_charge (a pure function, no store) -----------------------------------


def test_compose_charge_names_the_routine_graph_and_scope() -> None:
    charge = compose_charge(
        routine_name="gardening",
        routine_slug="gardening",
        graph_name="default",
        scope_slug="blizzard",
        scope_description="the hub itself",
        mode=RunMode.FULL,
        downgraded=False,
        baseline=None,
        note=None,
    )
    assert "Routine: gardening (slug: gardening, graph: default)" in charge
    assert "Scope: blizzard — the hub itself" in charge
    assert "Mode: full" in charge


def test_compose_charge_names_the_downgrade() -> None:
    charge = compose_charge(
        routine_name="gardening",
        routine_slug="gardening",
        graph_name="default",
        scope_slug="blizzard",
        scope_description="",
        mode=RunMode.FULL,
        downgraded=True,
        baseline=None,
        note=None,
    )
    assert "downgraded from delta" in charge


def test_compose_charge_names_the_baseline_revisions() -> None:
    baseline = FindingSet(
        project_id=_PROJECT,
        finding_set_id="fins_1",
        artifact_id="art_1",
        chunk_id="ch_prior",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "a1b2c3d"},
        measurement=None,
    )
    charge = compose_charge(
        routine_name="gardening",
        routine_slug="gardening",
        graph_name="default",
        scope_slug="blizzard",
        scope_description="",
        mode=RunMode.DELTA,
        downgraded=False,
        baseline=baseline,
        note=None,
    )
    assert "fins_1" in charge
    assert "blizzard@a1b2c3d" in charge


def test_compose_charge_appends_the_note_as_a_this_run_section() -> None:
    charge = compose_charge(
        routine_name="gardening",
        routine_slug="gardening",
        graph_name="default",
        scope_slug="blizzard",
        scope_description="",
        mode=RunMode.FULL,
        downgraded=False,
        baseline=None,
        note="focus on the auth module",
    )
    assert "This run" in charge
    assert "focus on the auth module" in charge


def test_compose_charge_omits_the_this_run_section_with_no_note() -> None:
    charge = compose_charge(
        routine_name="gardening",
        routine_slug="gardening",
        graph_name="default",
        scope_slug="blizzard",
        scope_description="",
        mode=RunMode.FULL,
        downgraded=False,
        baseline=None,
        note=None,
    )
    assert "This run" not in charge
