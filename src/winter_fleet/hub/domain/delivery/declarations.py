"""Resolve current delivery declarations for a page of chunks."""

from collections.abc import Mapping, Sequence

from winter_fleet.hub.domain.actions.declarations import GitCommits, UnconvergedDeliveryError
from winter_fleet.hub.domain.chunk.delivery_read import DeliverySources
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.config.repositories import RepositoryOutcome, resolve_chunk_repositories
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfig
from winter_fleet.hub.domain.projects.targets import Targets, branches, effective_targets


def declaring_chunks(chunks: Sequence[Chunk], sources: Mapping[str, DeliverySources]) -> list[Chunk]:
    """The chunks of ``chunks`` that declare delivery: a no-code marker beside commits. Only these need their captured
    targets read."""
    return [
        chunk
        for chunk in chunks
        if (source := sources.get(chunk.chunk_id)) is not None
        and source.commits
        and any(row.name.startswith("no-code/") for row in source.markers)
    ]


def delivery_declarations_for(
    chunks: Sequence[Chunk],
    sources: Mapping[str, DeliverySources],
    *,
    config: ProjectRepoConfig,
    captured: Mapping[str, Targets],
) -> dict[str, list[dict[str, str | None]]]:
    """Each no-code chunk's commit declarations, resolved on its effective branches, read without capturing any.
    ``config`` holds the chunks' projects with forges; ``captured`` at least the declaring chunks' captured targets."""
    relevant = declaring_chunks(chunks, sources)
    if not relevant:
        return {}
    records = config.linked_records()
    result: dict[str, list[dict[str, str | None]]] = {}
    for chunk in relevant:
        try:
            commits = GitCommits.of(sources[chunk.chunk_id].commits)
        except UnconvergedDeliveryError:
            continue
        effective = effective_targets(captured.get(chunk.chunk_id, {}), config.live(chunk.project_id))
        resolution = resolve_chunk_repositories(
            commits.origins(),
            records,
            config.read_forges().values(),
            minted_at=chunk.minted_at,
            linked=config.linked(chunk.project_id),
            branches=branches(effective),
        )
        if resolution.outcome is RepositoryOutcome.RESOLVED:
            result[chunk.chunk_id] = commits.payload(resolution.qualified, resolution)
    return result
