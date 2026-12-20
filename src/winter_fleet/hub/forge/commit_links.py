"""The landed-commit link binding: a landed repo's commit address on its repository record's forge."""

from __future__ import annotations

from collections.abc import Sequence

from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.commit_links import CommitLink, no_commit_link
from winter_fleet.hub.domain.config.repositories import (
    CommitOrigin,
    ConfiguredRepository,
    RepositoryId,
)
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfig
from winter_fleet.hub.forge.origin_links import origin_links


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
            result[chunk.chunk_id] = _lookup(chunk, linked, records, config)
        return result


def _lookup(
    chunk: Chunk,
    linked: frozenset[RepositoryId],
    records: list[ConfiguredRepository],
    config: ProjectRepoConfig,
) -> CommitLink:
    def link(repo: str, sha: str) -> str | None:
        resolved = origin_links(CommitOrigin.of(None, repo), records, config, minted_at=chunk.minted_at, linked=linked)
        return resolved[1].commit_url(resolved[0], sha) if resolved is not None else None

    return link
