"""The landed-commit link seam — a forge web address for each commit a chunk landed."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfig

#: A landed ``owner/repo`` and sha to its forge commit address, or ``None`` when none is known.
CommitLink = Callable[[str, str], str | None]


def no_commit_link(_repo: str, _sha: str) -> str | None:
    """The lookup a chunk with no forge address to give gets."""
    return None


class ILandedCommitLinks(Protocol):
    """Each given chunk's landed-commit lookup, projected from a repository config it is handed — it reads nothing."""

    def for_chunks(self, chunks: Sequence[Chunk], config: ProjectRepoConfig) -> dict[str, CommitLink]:
        """Each of ``chunks``' lookups keyed by chunk id, every chunk present, from ``config``: the chunks' projects,
        read with forges."""
        ...
