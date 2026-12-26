"""How a refusal writes the chunks it names to the caller it refuses.

A domain refusal carries chunk ids as fields, and may carry one of a project its caller does not view. The route
writes each through the request's narrowed reads, so an id it cannot read never reaches the answer."""

from __future__ import annotations

from collections.abc import Sequence

from winter_fleet.hub.scopes.narrowed import NarrowedReads
from winter_fleet.hub.tenancy import AllProjects
from winter_fleet.wire.chunk import CHUNK_IN_ANOTHER_PROJECT


def shown_chunks(reads: NarrowedReads, chunk_ids: Sequence[str]) -> list[str]:
    """``chunk_ids`` as ``reads``' caller is told of them: each one they view by its id, in order, then a single
    :data:`~winter_fleet.wire.chunk.CHUNK_IN_ANOTHER_PROJECT` for all the rest, so not even their number shows."""
    if isinstance(reads.scope.projects, AllProjects):
        return list(chunk_ids)
    viewed = reads.chunks.get_many(chunk_ids)
    shown = [chunk_id for chunk_id in chunk_ids if chunk_id in viewed]
    return shown if len(shown) == len(chunk_ids) else [*shown, CHUNK_IN_ANOTHER_PROJECT]


def shown_chunk(reads: NarrowedReads, chunk_id: str) -> str:
    """:func:`shown_chunks` for one chunk."""
    (shown,) = shown_chunks(reads, [chunk_id])
    return shown
