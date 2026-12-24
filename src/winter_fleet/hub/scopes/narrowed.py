"""The narrowed reads: a second family of read ports, opened for one request beneath its tenant's scope over a store
scope narrowed to the projects the request may read.

Every adapter of a tenant scope is one instance shared by every caller, so a narrowed scope is never given to one
(``src/winter_fleet/hub/scopes/tenants.py`` refuses it). :class:`NarrowedReads` holds adapters of its own instead, each
over the tenant's connections narrowed to the request's projects (``src/winter_fleet/hub/store/narrowed_wiring.py``
opens them), and hands each out as a port type of its own — not the tenant's port — so a route cannot be handed the
shared one in its place. Every read through it returns only the named projects' rows, and a write beneath it raises
``NarrowedWrite``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId, ProjectSlug
from winter_fleet.hub.tenancy import StoreScope


class NarrowedChunkReads:
    """The chunk records a narrowed request may read."""

    def __init__(self, records: IReadChunkRecordRepository) -> None:
        self._records = records

    def exists(self, chunk_id: str) -> bool:
        return self._records.exists(chunk_id)

    def get(self, chunk_id: str, *, transaction: ReadTransaction | None = None) -> Chunk | None:
        return self._records.get(chunk_id, transaction=transaction)

    def get_many(self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, Chunk]:
        return self._records.get_many(chunk_ids, transaction=transaction)

    def list_all(self) -> list[Chunk]:
        return self._records.list_all()


class NarrowedProjectReads:
    """The projects a narrowed request may read."""

    def __init__(self, projects: IReadProjectRepository) -> None:
        self._projects = projects

    def get(self, project_id: ProjectId, *, transaction: ReadTransaction | None = None) -> Project | None:
        return self._projects.get(project_id, transaction=transaction)

    def get_many(
        self, project_ids: list[ProjectId], *, transaction: ReadTransaction | None = None
    ) -> dict[ProjectId, Project]:
        return self._projects.get_many(project_ids, transaction=transaction)

    def list_all(self) -> list[Project]:
        return self._projects.list_all()

    def get_by_slug(self, slug: ProjectSlug) -> Project | None:
        return self._projects.get_by_slug(slug)


@dataclass(frozen=True)
class NarrowedReads:
    """One request's read ports over ``scope``, whose projects come from the gate after it admits the request."""

    scope: StoreScope
    chunks: NarrowedChunkReads
    projects: NarrowedProjectReads
