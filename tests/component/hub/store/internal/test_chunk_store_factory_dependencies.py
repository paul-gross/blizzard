"""The chunk-dependencies seam is exposed on the write bundle (``ChunkStores``) and through the read port a tenant's
container scope resolves (component tier) — the read port typed to the read Protocol so ``bzh:controller-read-only``
holds at type-check time; this asserts the runtime half: both carry the seam, and it is the same underlying adapter
instance."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from tests.support.scaffolding import build_hub, chunk_stores, migrate_to
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.dependencies import DependencyService
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.store.internal.chunk_dependencies_store import ChunkDependenciesStore

_NOW = datetime(2026, 9, 2, tzinfo=UTC)


def test_the_write_bundle_exposes_the_dependencies_seam(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")

    stores = chunk_stores(engine, FixedClock(instant=_NOW))

    assert isinstance(stores.dependencies, ChunkDependenciesStore)


def test_the_read_port_resolves_the_same_dependencies_adapter(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    dependencies: IReadChunkDependenciesRepository = hub.default_adapter(IReadChunkDependenciesRepository)

    # Identity, not just isinstance — the very same adapter instance `DependencyService`
    # holds for its own writes, not a second, disconnected object.
    assert dependencies is hub.default_adapter(DependencyService).dependencies
    assert isinstance(dependencies, ChunkDependenciesStore)
    assert dependencies.list_standing_edges() == []
