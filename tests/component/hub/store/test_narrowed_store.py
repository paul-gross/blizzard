"""The narrowed store over a migrated hub store: a read through a scope narrowed to a set of projects returns exactly
those projects' rows for every kind of ``reach`` — a table two parents from its project included — a dependency on a
hidden chunk from neither end, and nothing for an empty set; a narrowed scope writes nothing; and a request's narrowed
reads stand beside the tenant's shared adapters without touching them, whichever opens the tenant first.

Each project's rows are written raw, one per table, keyed by the project they hang from, so a missing or misplaced
predicate shows up as a wrong row."""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, event

from tests.support.scaffolding import add_tenant, configured_core, hub_level_connections, migrated_hub_at
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.registry.scopes import ScopeValues
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.utc import UtcDateTime
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.changes import ChangeOp, ConfigChange, Door, FieldChange, RecordKind
from winter_fleet.hub.domain.config.repositories import RepositoryId
from winter_fleet.hub.domain.config.work_sources import WorkSourceId
from winter_fleet.hub.domain.projects.links import LINKED_FIELD, RepositoryLink, SourceLink
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectId
from winter_fleet.hub.process_root import HubProcess
from winter_fleet.hub.scopes.narrowed import INarrowedReadsOpener, NarrowedChunkReads, NarrowedProjectReads
from winter_fleet.hub.scopes.tenants import NarrowedTenantScope
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore
from winter_fleet.hub.store.internal.project_store import ProjectStore
from winter_fleet.hub.store.narrowing import NarrowedWrite
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.tenant_guard import (
    GUARD_ENVIRONMENT_VARIABLE,
    UnscopedTenantStatement,
    guard_hub_statement,
    install_tenant_guard,
)
from winter_fleet.hub.tenancy import StoreScope, TenantId

_AT = datetime(2026, 1, 1, tzinfo=UTC)
_PROJECTS = ("proj_one", "proj_two")


@pytest.fixture
def guarded() -> Iterator[None]:
    """The process-wide tenant statement guard switched on, and the process left as it was found."""
    before = event.contains(Engine, "before_execute", guard_hub_statement)
    assert install_tenant_guard({GUARD_ENVIRONMENT_VARIABLE: "1"})
    yield
    if not before:
        event.remove(Engine, "before_execute", guard_hub_statement)


_serial = itertools.count()


def _value(column: sa.Column[Any]) -> Any:
    """A placeholder fitting ``column``'s type, distinct per call for a string or a number."""
    if isinstance(column.type, UtcDateTime):
        return _AT
    python_type = column.type.python_type
    if python_type is bool:
        return False
    if python_type in (int, float):
        return next(_serial)
    if python_type is datetime:
        return _AT
    if python_type is bytes:
        return b""
    return f"v{next(_serial)}"


def _row(table: sa.Table, tenant: TenantId, **values: Any) -> dict[str, Any]:
    row = {
        column.name: _value(column)
        for column in table.columns
        if not column.nullable and column.autoincrement is not True and column is not table.autoincrement_column
    }
    return {**row, "tenant_id": tenant, **values}


class _Store:
    """A migrated hub store holding one tenant with two projects, each with a row of every reach the cases read."""

    def __init__(self, engine: Engine, tenant: TenantId) -> None:
        self.engine = engine
        self.tenant = tenant

    def insert(self, table: sa.Table, **values: Any) -> None:
        with self.engine.begin() as conn:
            conn.execute(sa.insert(table).values(_row(table, self.tenant, **values)))

    def connections(self, projects: frozenset[str] | None) -> ScopedConnections:
        scope = StoreScope(self.tenant) if projects is None else StoreScope(self.tenant, projects)
        return hub_level_connections(self.engine).scoped(scope)

    def read(self, projects: frozenset[str] | None, table: sa.Table, key: str) -> set[str]:
        store = self.connections(projects)
        with store.read("narrowed") as conn:
            return {str(value) for value in conn.execute(store.select(table, table.c[key])).scalars()}


def _seed_project(store: _Store, project: str) -> None:
    """One row per reach for ``project``, every key ending in the project's id."""
    insert = store.insert
    chunk = f"ch_{project}"
    insert(s.projects, project_id=project, slug=f"slug-{project}")
    insert(s.work_items, work_item_id=f"wi_{project}", project_id=project)
    insert(s.config_changes, record_key=f"cc_{project}", project_id=project)
    insert(s.chunks, chunk_id=chunk, project_id=project)
    insert(s.artifacts, artifact_id=f"art_{project}", chunk_id=chunk)
    insert(s.event_log, chunk_id=chunk, kind=f"ev_{project}")
    insert(s.questions, question_id=f"q_{project}", chunk_id=chunk, project_id=project)
    insert(s.question_answers, question_id=f"q_{project}", answer=f"ans_{project}")
    insert(s.flow_submissions, submission_id=f"sub_{project}", chunk_id=chunk)
    insert(s.hub_turns, turn_id=f"turn_{project}", submission_id=f"sub_{project}")
    insert(s.cadences, cadence_id=f"cad_{project}", project_id=project)
    insert(s.cadence_chores, chore_id=f"chore_{project}", cadence_id=f"cad_{project}")
    insert(s.cadence_chore_scopes, chore_id=f"chore_{project}", scope_slug=f"scope_{project}")
    insert(s.work_sources, work_source_id=f"ws_{project}")
    insert(s.repositories, repository_id=f"repo_{project}")
    _link(store, project, f"ws_{project}", f"repo_{project}")
    insert(s.flows, flow_id=f"flow_{project}", repository_id=f"repo_{project}")


def _change(kind: RecordKind, project: str, record: str, revision: int, linked: bool | None) -> ConfigChange:
    """The change a link write carries — a flip of its standing when ``linked`` is given — keyed apart from the
    ``cc_`` rows a read counts."""
    return ConfigChange(
        recorded_at=_AT,
        actor="test",
        door=Door.API,
        record_kind=kind,
        record_key=f"lnk_{record}",
        revision=revision,
        op=ChangeOp.CREATE if linked is None else ChangeOp.EDIT,
        diff=() if linked is None else (FieldChange(LINKED_FIELD, not linked, linked),),
        project_id=project,
    )


def _link(store: _Store, project: str, source: str, repository: str) -> None:
    """``project`` linked to ``source`` and ``repository`` through the link writer."""
    links = ProjectLinkStore(store.connections(None))
    pid = ProjectId(project)
    links.create_source_link(
        SourceLink(project_id=pid, work_source_id=WorkSourceId(source), revision=1),
        change=_change(RecordKind.PROJECT_SOURCE_LINK, project, source, 1, None),
    )
    links.create_repository_link(
        RepositoryLink(project_id=pid, repository_id=RepositoryId(repository), revision=1),
        change=_change(RecordKind.PROJECT_REPOSITORY_LINK, project, repository, 1, None),
    )


def _set_standing(store: _Store, project: str, source: str, repository: str, *, revision: int, linked: bool) -> None:
    """``project``'s links to ``source`` and ``repository`` unlinked or relinked through the link writer, from
    ``revision - 1``."""
    links = ProjectLinkStore(store.connections(None))
    pid = ProjectId(project)
    links.record_source_link(
        SourceLink(project_id=pid, work_source_id=WorkSourceId(source), revision=revision, linked=linked),
        from_revision=revision - 1,
        change=_change(RecordKind.PROJECT_SOURCE_LINK, project, source, revision, linked),
    )
    links.record_repository_link(
        RepositoryLink(project_id=pid, repository_id=RepositoryId(repository), revision=revision, linked=linked),
        from_revision=revision - 1,
        change=_change(RecordKind.PROJECT_REPOSITORY_LINK, project, repository, revision, linked),
    )


@pytest.fixture
def store(tmp_path: Path) -> _Store:
    url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(url)
    engine = create_engine_from_url(url)
    seeded = _Store(engine, add_tenant(engine, "narrowed"))
    for project in _PROJECTS:
        _seed_project(seeded, project)
    seeded.insert(s.config_changes, record_key="cc_tenant", project_id=None)
    seeded.insert(s.event_log, chunk_id=None, kind="ev_tenant")
    seeded.insert(s.forges, forge_id="frg_tenant")
    return seeded


#: Each reach read, as (reach, table, the column naming its row, the prefix every seeded key carries).
_READS = [
    ("project", s.work_items, "work_item_id", "wi_"),
    ("project, a null one the tenant's", s.config_changes, "record_key", "cc_"),
    ("chunk", s.artifacts, "artifact_id", "art_"),
    ("chunk, a null one the tenant's", s.event_log, "kind", "ev_"),
    ("parent", s.question_answers, "answer", "ans_"),
    ("parent two from its project, through a chunk", s.hub_turns, "turn_id", "turn_"),
    ("parent two from its project, through a parent", s.cadence_chore_scopes, "scope_slug", "scope_"),
    ("linked work source", s.work_sources, "work_source_id", "ws_"),
    ("linked through a repository", s.flows, "flow_id", "flow_"),
]


@pytest.mark.parametrize(("reach", "table", "key", "prefix"), _READS, ids=[read[0] for read in _READS])
def test_a_narrowed_read_returns_exactly_the_named_projects_rows(
    store: _Store, guarded: None, reach: str, table: sa.Table, key: str, prefix: str
) -> None:
    one, two = _PROJECTS

    def read(projects: frozenset[str] | None) -> set[str]:
        # The link writer's own change rows carry another prefix.
        return {value for value in store.read(projects, table, key) if value.startswith(prefix)}

    assert read(frozenset({one})) == {f"{prefix}{one}"}
    assert read(frozenset({two})) == {f"{prefix}{two}"}
    assert read(frozenset(_PROJECTS)) == {f"{prefix}{one}", f"{prefix}{two}"}
    assert store.read(frozenset(), table, key) == set()
    assert {f"{prefix}{one}", f"{prefix}{two}"} <= read(None)


_LINKED_READS = [read for read in _READS if read[0].startswith("linked")]


@pytest.mark.parametrize(("reach", "table", "key", "prefix"), _LINKED_READS, ids=[read[0] for read in _LINKED_READS])
def test_a_narrowed_read_hides_an_unlinked_record_and_shows_it_again_once_relinked(
    store: _Store, guarded: None, reach: str, table: sa.Table, key: str, prefix: str
) -> None:
    one, two = _PROJECTS
    _set_standing(store, one, f"ws_{one}", f"repo_{one}", revision=2, linked=False)
    assert store.read(frozenset({one}), table, key) == set()
    assert store.read(frozenset(_PROJECTS), table, key) == {f"{prefix}{two}"}
    _set_standing(store, one, f"ws_{one}", f"repo_{one}", revision=3, linked=True)
    assert store.read(frozenset({one}), table, key) == {f"{prefix}{one}"}


def test_a_narrowed_read_of_a_shared_table_returns_every_row_and_of_a_tenant_table_none(
    store: _Store, guarded: None
) -> None:
    one, _ = _PROJECTS
    shared = store.read(None, s.urgencies, "urgency_id")
    assert shared, "the tenant holds its standard urgency"
    assert store.read(frozenset({one}), s.urgencies, "urgency_id") == shared
    assert store.read(frozenset(), s.urgencies, "urgency_id") == shared
    assert store.read(None, s.forges, "forge_id") == {"frg_tenant"}
    assert store.read(frozenset(_PROJECTS), s.forges, "forge_id") == set()


def test_a_dependency_on_a_hidden_chunk_is_returned_from_neither_end(store: _Store, guarded: None) -> None:
    one, two = _PROJECTS
    store.insert(s.chunks, chunk_id="ch_one_b", project_id=one)
    for dependency, dependent, prerequisite in [
        ("dep_hidden_prerequisite", f"ch_{one}", f"ch_{two}"),
        ("dep_hidden_dependent", f"ch_{two}", f"ch_{one}"),
        ("dep_visible", f"ch_{one}", "ch_one_b"),
    ]:
        store.insert(
            s.chunk_dependencies,
            dependency_id=dependency,
            dependent_chunk_id=dependent,
            prerequisite_chunk_id=prerequisite,
        )

    assert store.read(frozenset({one}), s.chunk_dependencies, "dependency_id") == {"dep_visible"}
    assert store.read(frozenset({two}), s.chunk_dependencies, "dependency_id") == set()
    assert store.read(frozenset(_PROJECTS), s.chunk_dependencies, "dependency_id") == {
        "dep_hidden_prerequisite",
        "dep_hidden_dependent",
        "dep_visible",
    }


def test_the_guard_fails_a_statement_on_a_narrowed_scope_that_lacks_its_predicate(store: _Store, guarded: None) -> None:
    narrowed = store.connections(frozenset({_PROJECTS[0]}))
    with narrowed.read("raw") as conn, pytest.raises(UnscopedTenantStatement, match="without its reach predicate"):
        conn.execute(sa.select(s.chunks).where(s.chunks.c.tenant_id == store.tenant))


def test_a_narrowed_scope_writes_nothing_even_on_a_read_connection(store: _Store) -> None:
    narrowed = store.connections(frozenset({_PROJECTS[0]}))
    with pytest.raises(NarrowedWrite), narrowed.write("narrowed"):
        pass
    with narrowed.read("narrowed") as conn:
        for write in (
            narrowed.insert(s.forges).values(_row(s.forges, store.tenant, forge_id="frg_x")),
            narrowed.update(s.chunks).values(model="m"),
            narrowed.delete(s.chunks),
        ):
            with pytest.raises(NarrowedWrite):
                conn.execute(write)
    assert store.read(None, s.chunks, "chunk_id") == {f"ch_{project}" for project in _PROJECTS}


# --- the request's narrowed reads beside the tenant's shared adapters ------------------------------------


@pytest.fixture
def process(store: _Store, tmp_path: Path) -> Iterator[HubProcess]:
    core = configured_core(store.engine, tmp_path, clock=FixedClock(_AT))
    yield core
    core.close()


def test_a_narrowed_scope_is_refused_where_the_tenants_shared_adapters_are_opened(
    store: _Store, process: HubProcess
) -> None:
    narrowed = StoreScope(store.tenant, frozenset({_PROJECTS[0]}))
    with pytest.raises(NarrowedTenantScope):
        process.tenants.open(narrowed)
    with pytest.raises(NarrowedTenantScope):
        process.tenants.resolve(narrowed, ProjectStore)
    with pytest.raises(NarrowedTenantScope):
        process.tenants.request(narrowed, ScopeValues())


def test_narrowed_reads_hold_read_ports_of_their_own_types_over_the_named_projects(
    store: _Store, process: HubProcess, guarded: None
) -> None:
    one, two = _PROJECTS
    request = process.tenants.request(StoreScope(store.tenant), ScopeValues())
    try:
        reads = request.resolver.get(INarrowedReadsOpener).open(frozenset({one}), tenant_view=False)
        shared_projects = request.resolver.get(IReadProjectRepository)
        shared_chunks = request.resolver.get(IReadChunkRecordRepository)
    finally:
        request.close()

    assert isinstance(reads.projects, NarrowedProjectReads)
    assert isinstance(reads.chunks, NarrowedChunkReads)
    assert not isinstance(reads.projects, ProjectStore)
    assert not isinstance(reads.chunks, ChunkRecordStore)
    assert reads.scope == StoreScope(store.tenant, frozenset({one}))

    assert [project.project_id for project in reads.projects.list_all()] == [one]
    assert reads.projects.get(ProjectId(two)) is None
    assert set(reads.projects.get_many([ProjectId(one), ProjectId(two)])) == {one}
    assert reads.chunks.exists(f"ch_{one}")
    assert not reads.chunks.exists(f"ch_{two}")
    visible = reads.chunks.get(f"ch_{one}")
    assert visible is not None
    assert visible.project_id == one
    assert reads.chunks.get(f"ch_{two}") is None
    assert set(reads.chunks.get_many([f"ch_{one}", f"ch_{two}"])) == {f"ch_{one}"}

    assert {one, two} <= {project.project_id for project in shared_projects.list_all()}
    assert shared_chunks.exists(f"ch_{two}")
    assert process.tenants.resolve(StoreScope(store.tenant), ScopedConnections).scope == StoreScope(store.tenant)


def _narrowed_request(process: HubProcess, tenant: TenantId) -> set[str]:
    request = process.tenants.request(StoreScope(tenant), ScopeValues())
    try:
        reads = request.resolver.get(INarrowedReadsOpener).open(frozenset({_PROJECTS[0]}), tenant_view=False)
        return {project.project_id for project in reads.projects.list_all()}
    finally:
        request.close()


def _tenant_request(process: HubProcess, tenant: TenantId) -> set[str]:
    request = process.tenants.request(StoreScope(tenant), ScopeValues())
    try:
        return {project.project_id for project in request.resolver.get(IReadProjectRepository).list_all()}
    finally:
        request.close()


@pytest.mark.parametrize("first", ["narrowed", "tenant-wide"])
def test_two_requests_in_one_tenant_each_read_their_own_scope_whichever_opens_it_first(
    store: _Store, process: HubProcess, guarded: None, first: str
) -> None:
    requests: dict[str, Callable[[HubProcess, TenantId], set[str]]] = {
        "narrowed": _narrowed_request,
        "tenant-wide": _tenant_request,
    }
    order = [first, *(name for name in requests if name != first)]
    opened = threading.Event()
    results: dict[str, set[str]] = {}

    def run(name: str) -> None:
        if name != first:
            opened.wait(timeout=10)
        results[name] = requests[name](process, store.tenant)
        opened.set()

    threads = [threading.Thread(target=run, args=(name,)) for name in order]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert results["narrowed"] == {_PROJECTS[0]}
    assert set(_PROJECTS) <= results["tenant-wide"]
    assert results["tenant-wide"] != results["narrowed"]


def test_two_requests_racing_to_open_one_tenant_each_read_their_own_scope(
    store: _Store, process: HubProcess, guarded: None
) -> None:
    start = threading.Barrier(2)
    results: dict[str, set[str]] = {}

    def run(name: str, request: Callable[[HubProcess, TenantId], set[str]]) -> None:
        start.wait(timeout=10)
        results[name] = request(process, store.tenant)

    threads = [
        threading.Thread(target=run, args=("narrowed", _narrowed_request)),
        threading.Thread(target=run, args=("tenant-wide", _tenant_request)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert results["narrowed"] == {_PROJECTS[0]}
    assert set(_PROJECTS) <= results["tenant-wide"]


def test_the_guard_fails_a_second_unpredicated_use_of_a_table_the_statement_narrows_once(
    store: _Store, guarded: None
) -> None:
    narrowed = store.connections(frozenset({_PROJECTS[0]}))
    chunks = s.chunks
    raw_ids = sa.select(chunks.c.chunk_id).where(chunks.c.tenant_id == store.tenant)
    for statement in (
        sa.union(narrowed.select(chunks, chunks.c.chunk_id), raw_ids),
        narrowed.select(chunks).where(chunks.c.chunk_id.in_(raw_ids)),
    ):
        with narrowed.read("raw") as conn, pytest.raises(UnscopedTenantStatement, match="without its reach predicate"):
            conn.execute(statement)
