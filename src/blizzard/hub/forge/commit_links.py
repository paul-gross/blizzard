"""The landed-commit link binding: a landed repo's commit address on its repository record's forge."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from blizzard.hub.domain.chunk.model import Chunk
from blizzard.hub.domain.chunk.ports.commit_links import CommitLink, no_commit_link
from blizzard.hub.domain.config.forges import ConfiguredForge, ForgeId
from blizzard.hub.domain.config.repositories import (
    CommitOrigin,
    ConfiguredRepository,
    RepositoryId,
    resolve_origin_record,
)
from blizzard.hub.domain.projects.repo_config import ProjectRepoConfig
from blizzard.hub.forge.web import web_links


class LandedCommitLinks:
    """Resolves a landed name by delivery's rules — among the records the chunk's project links, standing at the
    chunk's mint time — and asks that record's forge kind for the commit address. A chunk with no project, and a
    name resolving to no one record, get ``None``."""

    def for_chunks(self, chunks: Sequence[Chunk], config: ProjectRepoConfig) -> dict[str, CommitLink]:
        records = config.linked_records()
        result: dict[str, CommitLink] = {}
        for chunk in chunks:
            linked = config.linked(chunk.project_id)
            if not linked:
                result[chunk.chunk_id] = no_commit_link
                continue
            result[chunk.chunk_id] = _lookup(chunk, linked, records, config.forges)
        return result


def _lookup(
    chunk: Chunk,
    linked: frozenset[RepositoryId],
    records: list[ConfiguredRepository],
    forges: Mapping[ForgeId, ConfiguredForge],
) -> CommitLink:
    def link(repo: str, sha: str) -> str | None:
        record = resolve_origin_record(
            CommitOrigin.of(None, repo), records, forges.values(), minted_at=chunk.minted_at, linked=linked
        )
        if record is None:
            return None
        links = web_links(forges[record.fields.forge_id])
        return links.commit_url(record.fields, sha) if links is not None else None

    return link
