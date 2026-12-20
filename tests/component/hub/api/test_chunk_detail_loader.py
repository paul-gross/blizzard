"""``ChunkDetailLoader.load`` — one read unit, one connection, each shared read made once (component tier).

The chunk holds a git-commit artifact, so its config reads forges, and an open flow submission on its project's own
repository, so its flow line reads the chunk's own facts and that repository's record — the reads the loader already
holds, which it must not make again."""

from __future__ import annotations

from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import (
    DEFAULT_FIXTURE_REPOSITORIES,
    HubHarness,
    RepositorySeed,
    build_hub,
    connection_checkouts,
    hub_store_connections,
    make_ready,
    pointer_token,
    rebuilt_default_service,
    report_lease,
    seed_repositories,
)
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.api.chunk_detail import ChunkDetailLoader, render_chunk_detail
from winter_fleet.hub.api.flow_places import FlowLineReads, LineKnown
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import IReadChunkWorkRefsRepository
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeId
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, RepositoryId
from winter_fleet.hub.domain.delivery.flows import FlowResource
from winter_fleet.hub.domain.delivery.lines import FlowLineFactory
from winter_fleet.hub.domain.delivery.node_defaults import LiveNodeDefaults
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlowViews
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits, ReadTransaction, Transaction
from winter_fleet.hub.domain.projects.links import RepositoryLink
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfigs
from winter_fleet.hub.store.internal.chunk_facts_store import ChunkFactsStore
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.flow_store import FlowStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.work_sources.source import IWorkSourceBindings, IWorkSourceRegistry

_BUILD_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: deliver
        fail:
          description: Incomplete.
          to: build
  deliver:
    executor: hub
    action: pass
    judgement:
      choices:
        success:
          description: Delivered.
          to: done
        failure:
          description: Failed to deliver.
          to: build
"""

_COMMIT = {
    "name": "acme/widget",
    "kind": "git_commit",
    "repo": "acme/widget",
    "branch_name": "feature/widget",
    "commit_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
}


class _CountingFacts(ChunkFactsStore):
    """How many times each chunk id reaches any facts read."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        super().__init__(store, clock)
        self.ids: list[str] = []

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts | None:
        self.ids.append(chunk_id)
        return super().load_facts(chunk_id, transaction=transaction)

    def facts_of(self, chunk: Chunk, *, transaction: ReadTransaction | None = None) -> ChunkFacts | None:
        self.ids.append(chunk.chunk_id)
        return super().facts_of(chunk, transaction=transaction)

    def load_facts_for(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, ChunkFacts]:
        self.ids.extend(chunk_ids)
        return super().load_facts_for(chunk_ids, transaction=transaction)

    def status_facts_for(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, ChunkFacts]:
        self.ids.extend(chunk_ids)
        return super().status_facts_for(chunk_ids, transaction=transaction)


class _CountingChunks(ChunkRecordStore):
    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        super().__init__(store, clock)
        self.reads: list[list[str]] = []

    def get_many(self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, Chunk]:
        self.reads.append(list(chunk_ids))
        return super().get_many(chunk_ids, transaction=transaction)


class _CountingLinks(ProjectLinkStore):
    def __init__(self, store: ScopedConnections) -> None:
        super().__init__(store)
        self.reads = 0

    def repositories_of_projects(
        self, project_ids: Sequence[ProjectId], *, transaction: ReadTransaction | None = None
    ) -> dict[ProjectId, list[RepositoryLink]]:
        self.reads += 1
        return super().repositories_of_projects(project_ids, transaction=transaction)


class _CountingRecords(RepositoryRecordStore):
    def __init__(self, store: ScopedConnections) -> None:
        super().__init__(store)
        self.reads: list[list[RepositoryId]] = []

    def get_many(
        self, repository_ids: list[RepositoryId], *, transaction: ReadTransaction | None = None
    ) -> dict[RepositoryId, ConfiguredRepository]:
        self.reads.append(list(repository_ids))
        return super().get_many(repository_ids, transaction=transaction)


class _CountingForges(ForgeRecordStore):
    def __init__(self, store: ScopedConnections) -> None:
        super().__init__(store)
        self.reads = 0

    def get_many(
        self, forge_ids: list[ForgeId], *, transaction: ReadTransaction | None = None
    ) -> dict[ForgeId, ConfiguredForge]:
        self.reads += 1
        return super().get_many(forge_ids, transaction=transaction)


class _ObservedUnits:
    """The tenant's read units, recording the connections checked out while each is open and whether one is."""

    def __init__(self, units: IHubReadUnits, hub: HubHarness) -> None:
        self._units = units
        self._hub = hub
        self.open = False
        self.checkouts: list[int] = []

    @contextmanager
    def read(self) -> Generator[ReadTransaction]:
        with connection_checkouts(self._hub.engine) as checkouts, self._units.read() as unit:
            self.open = True
            try:
                yield unit
            finally:
                self.open = False
        self.checkouts.append(len(checkouts))


class _ObservedSources:
    """The tenant's work-source registry, recording whether a read unit was open at each bindings call."""

    def __init__(self, sources: IWorkSourceRegistry, units: _ObservedUnits) -> None:
        self._sources = sources
        self._units = units
        self.during_unit: list[bool] = []

    def bindings(self, source_keys: Iterable[str]) -> IWorkSourceBindings:
        self.during_unit.append(self._units.open)
        return self._sources.bindings(source_keys)


def _seed(hub: HubHarness) -> tuple[str, RepositoryId]:
    """A chunk whose build passed with a commit on its project's linked repository, holding an open submission on
    that repository's flow; its id and the repository's."""
    graph = hub.client.post("/api/graphs", json={"definition_yaml": _BUILD_YAML})
    build = next(n["node_id"] for n in graph.json()["nodes"] if n["name"] == "build")
    pointer = {"source": "default", "ref": "7"}
    chunk_id = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]}).json()["chunk_id"]
    make_ready(hub, chunk_id)
    hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e1"]},
    )
    report_lease(hub, chunk_id, epoch=1, seq=1)
    completed = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": build, "artifacts": [_COMMIT]},
    )
    assert completed.status_code == 200, completed.text
    record = RepositoryRecordStore(hub_store_connections(hub.engine)).resolve("acme-widget")
    assert record is not None
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id]) as unit:
        FlowStore(hub_store_connections(hub.engine), hub.clock).submit(
            chunk_id,
            node_id=build,
            epoch=1,
            generation=0,
            resources=[FlowResource(record.repository_id, "main")],
            at=hub.clock.now(),
            transaction=unit,
        )
    return chunk_id, record.repository_id


def test_the_loader_reads_on_one_connection_and_reads_each_shared_value_once(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, repository_id = _seed(hub)
    conns = hub_store_connections(hub.engine)
    facts = _CountingFacts(conns, hub.clock)
    links = _CountingLinks(conns)
    records = _CountingRecords(conns)
    forges = _CountingForges(conns)
    units = _ObservedUnits(hub.default_adapter(IHubReadUnits), hub)
    sources = _ObservedSources(hub.default_adapter(IWorkSourceRegistry), units)
    lines = rebuilt_default_service(
        hub,
        FlowLineReads,
        lines=FlowLineFactory(
            facts=facts,
            record=hub.default_adapter(IReadChunkRecordRepository),
            graphs=hub.default_adapter(IReadGraphRepository),
            node_defaults=hub.default_adapter(LiveNodeDefaults),
        ),
        repositories=records,
    )
    loader = rebuilt_default_service(
        hub,
        ChunkDetailLoader,
        units=units,
        facts=facts,
        holders=LiveHolderReads(work_refs=hub.default_adapter(IReadChunkWorkRefsRepository), facts=facts),
        repo_configs=ProjectRepoConfigs(links=links, records=records, forges=forges),
        work_sources=cast(IWorkSourceRegistry, sources),
        lines=lines,
    )

    inputs = loader.load(chunk_id)

    assert inputs is not None
    assert [place.repository_slug for place in inputs.flow_places] == ["acme-widget"]
    assert units.checkouts == [1]
    assert sources.during_unit == [False]
    assert facts.ids.count(chunk_id) == 1
    assert links.reads == 1
    assert forges.reads == 1
    assert len(records.reads) == 1
    assert repository_id in records.reads[0]
    detail = render_chunk_detail(inputs)
    assert hub.client.get(f"/api/chunks/{chunk_id}").json() == detail.model_dump(mode="json")


def _seed_second(hub: HubHarness, tmp_path: Path, shared: RepositoryId) -> tuple[str, RepositoryId]:
    """A second chunk holding an open submission on ``shared``'s flow and on an unlinked repository's; its id and
    that repository's."""
    seed = DEFAULT_FIXTURE_REPOSITORIES[0]
    other = RepositorySeed(seed.api_base, "acme", "gadget", "main", seed.secret_name)
    seed_repositories(hub.engine, [other], tmp_path=tmp_path, link=False)
    record = RepositoryRecordStore(hub_store_connections(hub.engine)).resolve("acme-gadget")
    assert record is not None
    pointer = {"source": "default", "ref": "8"}
    chunk_id = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]}).json()["chunk_id"]
    make_ready(hub, chunk_id)
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id]) as unit:
        FlowStore(hub_store_connections(hub.engine), hub.clock).submit(
            chunk_id,
            node_id="build",
            epoch=1,
            generation=0,
            resources=[FlowResource(shared, "main"), FlowResource(record.repository_id, "main")],
            at=hub.clock.now(),
            transaction=unit,
        )
    return chunk_id, record.repository_id


def test_a_line_reads_only_what_it_was_not_handed_and_keeps_both(tmp_path: Path) -> None:
    """Handed one chunk and one repository, the line reads only the other chunk and repository, and holds all four."""
    hub = build_hub(tmp_path)
    known_id, shared = _seed(hub)
    other_id, other_repository = _seed_second(hub, tmp_path, shared)
    conns = hub_store_connections(hub.engine)
    facts = _CountingFacts(conns, hub.clock)
    chunks = _CountingChunks(conns, hub.clock)
    records = _CountingRecords(conns)
    reads = rebuilt_default_service(
        hub,
        FlowLineReads,
        lines=FlowLineFactory(
            facts=facts,
            record=chunks,
            graphs=hub.default_adapter(IReadGraphRepository),
            node_defaults=hub.default_adapter(LiveNodeDefaults),
        ),
        repositories=records,
    )
    chunk = ChunkRecordStore(conns, hub.clock).get(known_id)
    known_facts = ChunkFactsStore(conns, hub.clock).load_facts(known_id)
    shared_record = RepositoryRecordStore(conns).get_many([shared])[shared]
    other_facts = ChunkFactsStore(conns, hub.clock).load_facts(other_id)
    assert chunk is not None and known_facts is not None and other_facts is not None
    flow_views = hub.default_adapter(IReadFlowViews)
    own = flow_views.open_submissions_of([known_id])

    read = reads.read(
        flow_views.open_submissions_on(sorted({flow.flow_id for sub in own for flow in sub.flows})),
        known=LineKnown(chunks={known_id: (chunk, known_facts)}, repositories={shared: shared_record}),
    )

    assert facts.ids == [other_id]
    assert chunks.reads == [[other_id]]
    assert records.reads == [[other_repository]]
    assert read.line.facts[known_id] is known_facts
    assert read.line.facts[other_id] == other_facts
    assert read.repositories[shared] is shared_record
    assert read.repositories[other_repository].repository_id == other_repository


def test_a_line_s_nodes_hold_both_the_handed_and_the_read_chunks(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    known_id, shared = _seed(hub)
    other_id, _ = _seed_second(hub, tmp_path, shared)
    conns = hub_store_connections(hub.engine)
    chunks = _CountingChunks(conns, hub.clock)
    factory = FlowLineFactory(
        facts=ChunkFactsStore(conns, hub.clock),
        record=chunks,
        graphs=hub.default_adapter(IReadGraphRepository),
        node_defaults=hub.default_adapter(LiveNodeDefaults),
    )
    chunk = ChunkRecordStore(conns, hub.clock).get(known_id)
    assert chunk is not None

    nodes = factory.nodes([known_id, other_id], known={known_id: chunk})

    assert chunks.reads == [[other_id]]
    assert {chunk_id for chunk_id, _ in nodes} == {known_id, other_id}
