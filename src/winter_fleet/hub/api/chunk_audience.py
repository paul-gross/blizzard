"""Who a chunk's views are rendered for: what of the tenant they see, and whether they are told of its runners."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from winter_fleet.hub.domain.chunk.dependencies import HiddenDependencies
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction


@dataclass(frozen=True)
class Confined:
    """A reader kept to some projects: the chunks of those, and what is told of the edges to any other."""

    projects: frozenset[str]
    records: IReadChunkRecordRepository
    hidden: HiddenDependencies


@dataclass(frozen=True)
class ChunkAudience:
    """One reader of chunks. ``confined`` is ``None`` for one who sees every project's."""

    names_runners: bool
    confined: Confined | None

    def sees(self, chunk: Chunk) -> bool:
        return self.confined is None or chunk.project_id in self.confined.projects

    def shown(self, chunk_ids: Collection[str], *, transaction: ReadTransaction | None = None) -> frozenset[str] | None:
        """Those of ``chunk_ids`` the reader sees; ``None``, with nothing read, for one who sees them all."""
        if self.confined is None:
            return None
        return frozenset(self.confined.records.get_many(sorted(chunk_ids), transaction=transaction))


def whole_tenant() -> ChunkAudience:
    """The audience of the tenant's own views: every chunk, runners named."""
    return ChunkAudience(names_runners=True, confined=None)
