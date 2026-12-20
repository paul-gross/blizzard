"""The repositories a set of projects links, as one value: each project's links, the repository records they name, and
those records' forges — read once by :class:`ProjectRepoConfigs` and shared by every projection a chunk read renders
from them (delivery declarations, commit and branch links, repository targets)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeId, IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    IReadRepositoryRecordRepository,
    RepositoryId,
)
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.domain.projects.links import IReadProjectLinks, RepositoryLink
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.projects.targets import (
    BranchTarget,
    TargetChunk,
    Targets,
    effective_targets,
    live_targets,
    with_records,
)


class ForgesNotRead(RuntimeError):
    """A forge address was asked of a :class:`ProjectRepoConfig` resolved without ``with_forges``."""


@domain_model
@dataclass(frozen=True)
class ProjectRepoConfig:
    """The standing repository links of some projects, the records those links name plus any further ones the reader
    asked for — retired included — and the forges of the linked records, ``None`` when they were not read."""

    links: Mapping[ProjectId, Sequence[RepositoryLink]]
    records: Mapping[RepositoryId, ConfiguredRepository]
    forges: Mapping[ForgeId, ConfiguredForge] | None

    def read_forges(self) -> Mapping[ForgeId, ConfiguredForge]:
        """The linked records' forges; :class:`ForgesNotRead` for a config resolved without them."""
        if self.forges is None:
            raise ForgesNotRead
        return self.forges

    def links_of(self, project_id: ProjectId | None) -> Sequence[RepositoryLink]:
        """The project's standing links; none for no project, or one the config was not read for."""
        return self.links.get(project_id, ()) if project_id is not None else ()

    def linked(self, project_id: ProjectId | None) -> frozenset[RepositoryId]:
        """The ids of the repositories the project links."""
        return frozenset(link.repository_id for link in self.links_of(project_id))

    def linked_records(self) -> list[ConfiguredRepository]:
        """The records any of the config's projects links, in the order they were read."""
        linked = {link.repository_id for rows in self.links.values() for link in rows}
        return [record for record in self.records.values() if record.repository_id in linked]

    def live(self, project_id: ProjectId | None) -> dict[RepositoryId, BranchTarget]:
        """The project's live targets (:func:`live_targets`); none for no project."""
        return live_targets(self.links_of(project_id), self.records) if project_id is not None else {}


def chunk_repository_targets(
    chunk: TargetChunk, captured: Targets, config: ProjectRepoConfig
) -> list[tuple[BranchTarget, ConfiguredRepository]]:
    """The chunk's effective targets with their records (:func:`with_records`): each ``captured`` one, else its live
    preview. ``config`` holds the chunk's project and every captured repository."""
    return with_records(effective_targets(captured, config.live(chunk.project_id)), config.records)


class ProjectRepoConfigs:
    """The one reader of :class:`ProjectRepoConfig`: one read each of links, records and forges."""

    def __init__(
        self,
        *,
        links: IReadProjectLinks,
        records: IReadRepositoryRecordRepository,
        forges: IReadForgeRepository,
    ) -> None:
        self._links = links
        self._records = records
        self._forges = forges

    def resolve(
        self,
        project_ids: Iterable[ProjectId | None],
        *,
        repositories: Iterable[RepositoryId] = (),
        with_forges: bool = False,
        transaction: ReadTransaction | None = None,
    ) -> ProjectRepoConfig:
        """The config of ``project_ids``: their links, then the records they link plus ``repositories`` in one read,
        then — with ``with_forges`` — the linked records' forges, left unread (``None``) otherwise. A read with nothing
        to name is not made. Every read joins ``transaction`` when one is given."""
        ids = sorted({project_id for project_id in project_ids if project_id is not None})
        links = self._links.repositories_of_projects(ids, transaction=transaction) if ids else {}
        linked = {link.repository_id for rows in links.values() for link in rows}
        wanted = sorted(linked | set(repositories))
        records = self._records.get_many(wanted, transaction=transaction) if wanted else {}
        forge_ids = list({record.fields.forge_id for record in records.values() if record.repository_id in linked})
        forges: Mapping[ForgeId, ConfiguredForge] | None = None
        if with_forges:
            forges = self._forges.get_many(forge_ids, transaction=transaction) if forge_ids else {}
        return ProjectRepoConfig(links=links, records=records, forges=forges)
