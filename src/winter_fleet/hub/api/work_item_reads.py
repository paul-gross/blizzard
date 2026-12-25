"""The work-item pass-through read shared by the per-chunk and the bulk routes.

One read path for both, so the two cannot drift: a bulk read is the per-chunk read over many chunks, with the calls
bounded by the sources the chunks' pointers name rather than by the pointers (``bzh:bulk-reconstitution``). The
orchestration returns domain values (:mod:`winter_fleet.hub.work_sources.reads`); this maps them to the wire."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from functools import partial
from typing import Annotated, Protocol

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems_runners
from winter_fleet.hub.api.access import anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.work_item_authors import AuthorNames, author_names, author_view
from winter_fleet.hub.domain.chunk.model import Chunk, WorkRef
from winter_fleet.hub.scopes.narrowed import NarrowedReads
from winter_fleet.hub.work_sources.reads import IWorkSourceContents, ReadWorkItem, read_work_items
from winter_fleet.hub.work_sources.source import AuthorView
from winter_fleet.wire.chunk import ChunkWorkItemsView, WorkItemEntry

#: The most chunk ids one bulk read names.
MAX_BULK_CHUNK_IDS = 100

router = APIRouter(
    prefix="/api",
    tags=["chunks"],
    dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)],
)


class IWorkItemChunks(Protocol):
    """The chunk records a work-item read resolves its ids through: the tenant's, or a request's narrowed ones."""

    def get_many(self, chunk_ids: Sequence[str]) -> dict[str, Chunk]: ...


class IWorkItemHolders(Protocol):
    """The live-holder read a hub item's address needs: the tenant's, or a request's narrowed one."""

    def live_holders(self, pointers: Iterable[WorkRef]) -> dict[WorkRef, str]: ...


def read_chunk_work_items(
    chunk_ids: Sequence[str],
    *,
    records: IWorkItemChunks,
    work_refs: IWorkItemHolders,
    sources: IWorkSourceContents,
    clock: IClock,
    names: Callable[[Iterable[AuthorView | None]], AuthorNames],
    include_comments: bool,
) -> dict[str, list[WorkItemEntry]]:
    """Each resolved chunk's work-item entries, keyed by chunk id; an id that does not resolve is absent. One chunk
    read, one live-holder read, one read per source and one read of the authors' ``names`` serve the whole set."""
    chunks = records.get_many(list(dict.fromkeys(chunk_ids)))
    if not chunks:
        return {}
    refs = {chunk_id: chunk.work_refs for chunk_id, chunk in chunks.items()}
    holders = work_refs.live_holders([ref for chunk_refs in refs.values() for ref in chunk_refs])
    read = read_work_items(refs, sources=sources, live_holders=holders, include_comments=include_comments)
    answered_at = iso_utc(clock.now())
    authors = names(item.author for items in read.values() for item in items)
    return {chunk_id: [_entry(item, answered_at, authors) for item in items] for chunk_id, items in read.items()}


def viewed_chunk_work_items(
    chunk_ids: Sequence[str], reads: NarrowedReads, clock: IClock, *, include_comments: bool
) -> dict[str, list[WorkItemEntry]]:
    """:func:`read_chunk_work_items` as a person reads it, through their request's narrowed reads: a chunk they do not
    view is absent, as an unknown one is."""
    return read_chunk_work_items(
        chunk_ids,
        records=reads.chunks,
        work_refs=reads.holders,
        sources=reads.contents,
        clock=clock,
        names=partial(author_names, reads),
        include_comments=include_comments,
    )


def _entry(item: ReadWorkItem, answered_at: str, authors: AuthorNames) -> WorkItemEntry:
    return WorkItemEntry(
        source=item.pointer.source,
        ref=item.pointer.ref,
        slug=item.slug,
        label=item.label,
        web_url=item.web_url,
        hub_source=item.hub_source,
        fetched_at=iso_utc(item.fetched_at) if item.fetched_at is not None else answered_at,
        title=item.title,
        body=item.body,
        comments=list(item.comments),
        error=item.error,
        author=author_view(item.author, authors) if item.author is not None else None,
        stated_priority=item.stated_priority,
    )


@router.get(
    "/work-items",
    response_model=ChunkWorkItemsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def get_bulk_work_items(
    reads: Viewed,
    clock: FromDishka[IClock],
    chunk_id: Annotated[list[str], Query(max_length=MAX_BULK_CHUNK_IDS)],
    include_comments: bool = False,
) -> ChunkWorkItemsView:
    """Many chunks' pass-through work items in one read — repeatable ``chunk_id``, at most 100 (``422`` beyond).
    A GitHub source is asked at most once however many items it holds, and not at all when every item is held. An
    unknown or ephemeral chunk id is omitted, never a 404; a per-pointer failure is that entry's own ``error``.
    Comments are empty unless ``include_comments``. A chunk of a project where ``fleet:view`` does not count is omitted
    as an unknown one."""
    if not chunk_id:
        raise ProblemHTTPException(problems_runners.work_items_chunk_ids_required_problem)
    return ChunkWorkItemsView(chunks=viewed_chunk_work_items(chunk_id, reads, clock, include_comments=include_comments))
