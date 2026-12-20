"""Origin to web links: the one step both a landed commit's link and an artifact's branch link resolve through."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from winter_fleet.hub.domain.config.repositories import (
    CommitOrigin,
    ConfiguredRepository,
    RepositoryFields,
    RepositoryId,
    resolve_origin_record,
)
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfig
from winter_fleet.hub.forge.web import IForgeWebLinks, web_links


def origin_links(
    origin: CommitOrigin,
    records: Sequence[ConfiguredRepository],
    config: ProjectRepoConfig,
    *,
    minted_at: datetime,
    linked: frozenset[RepositoryId],
) -> tuple[RepositoryFields, IForgeWebLinks] | None:
    """The one record ``origin`` resolves to by delivery's rules — among the linked ``records``, standing at
    ``minted_at`` — and its forge's link binding. ``None`` when it resolves to no one record or its forge kind has no
    binding. ``config`` holds the records' forges."""
    forges = config.read_forges()
    record = resolve_origin_record(origin, list(records), forges.values(), minted_at=minted_at, linked=linked)
    if record is None:
        return None
    links = web_links(forges[record.fields.forge_id])
    return (record.fields, links) if links is not None else None
