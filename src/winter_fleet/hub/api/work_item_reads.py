"""The work-item pass-through read shared by the per-chunk and the bulk routes.

One read path for both, so the two cannot drift: a bulk read is the per-chunk read over many chunks, with the calls
bounded by the sources the chunks' pointers name rather than by the pointers (``bzh:bulk-reconstitution``). The
orchestration returns domain values (:mod:`winter_fleet.hub.work_sources.reads`); this maps them to the wire."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems_runners
from winter_fleet.hub.api.access import RequestAccess, anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.locators import in_projects
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.reach import AllProjects
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.work_sources.reads import ReadWorkItem, read_work_items
from winter_fleet.hub.work_sources.source import AuthorView, IWorkSourceRegistry
from winter_fleet.wire.chunk import ChunkWorkItemsView, WorkItemEntry
from winter_fleet.wire.work_source import WorkItemAuthorView

#: The most chunk ids one bulk read names.
MAX_BULK_CHUNK_IDS = 100

router = APIRouter(
    prefix="/api",
    tags=["chunks"],
    dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)],
)


def read_chunk_work_items(
    chunk_ids: Sequence[str],
    *,
    records: IReadChunkRecordRepository,
    work_refs: LiveHolderReads,
    sources: IWorkSourceRegistry,
    clock: IClock,
    runners: IReadRunnerRegistry,
    include_comments: bool,
) -> dict[str, list[WorkItemEntry]]:
    """Each resolved chunk's work-item entries, keyed by chunk id; an id that does not resolve is absent. One chunk
    read, one live-holder read, one read per source and one runner-name read serve the whole set."""
    chunks = records.get_many(list(dict.fromkeys(chunk_ids)))
    if not chunks:
        return {}
    refs = {chunk_id: chunk.work_refs for chunk_id, chunk in chunks.items()}
    holders = work_refs.live_holders([ref for chunk_refs in refs.values() for ref in chunk_refs])
    read = read_work_items(refs, sources=sources, live_holders=holders, include_comments=include_comments)
    answered_at = iso_utc(clock.now())
    runner_names = runners.names_for(
        item.author.runner_id
        for items in read.values()
        for item in items
        if item.author is not None and item.author.runner_id is not None
    )
    return {chunk_id: [_entry(item, answered_at, runner_names) for item in items] for chunk_id, items in read.items()}


def _entry(item: ReadWorkItem, answered_at: str, runner_names: Mapping[str, str]) -> WorkItemEntry:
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
        author=_author_view(item.author, runner_names) if item.author is not None else None,
        stated_priority=item.stated_priority,
    )


def _author_view(author: AuthorView, runner_names: Mapping[str, str]) -> WorkItemAuthorView:
    """A seam-level :class:`AuthorView` onto the wire — no vocabulary resolved here: the
    source already resolved it, this only reshapes the fields and names a fleet author's
    runner out of ``runner_names``, the caller's one batched read."""
    return WorkItemAuthorView(
        kind=author.kind,
        user_id=author.user_id,
        login=author.login,
        runner_id=author.runner_id,
        runner_name=runner_names.get(author.runner_id) if author.runner_id is not None else None,
        chunk_id=author.chunk_id,
        node_name=author.node_name,
    )


@router.get(
    "/work-items",
    response_model=ChunkWorkItemsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def get_bulk_work_items(
    records: FromDishka[IReadChunkRecordRepository],
    work_refs: FromDishka[LiveHolderReads],
    sources: FromDishka[IWorkSourceRegistry],
    clock: FromDishka[IClock],
    runners: FromDishka[IReadRunnerRegistry],
    chunk_id: Annotated[list[str], Query(max_length=MAX_BULK_CHUNK_IDS)],
    access: RequestAccess,
    include_comments: bool = False,
) -> ChunkWorkItemsView:
    """Many chunks' pass-through work items in one read — repeatable ``chunk_id``, at most 100 (``422`` beyond).
    A GitHub source is asked at most once however many items it holds, and not at all when every item is held. An
    unknown or ephemeral chunk id is omitted, never a 404; a per-pointer failure is that entry's own ``error``.
    Comments are empty unless ``include_comments``. A chunk of a project where ``fleet:view`` does not count is omitted
    as an unknown one."""
    if not chunk_id:
        raise ProblemHTTPException(problems_runners.work_items_chunk_ids_required_problem)
    where = access.where(Permission.FLEET_VIEW)
    viewable = chunk_id
    if not isinstance(where, AllProjects):
        found = records.get_many(list(dict.fromkeys(chunk_id)))
        viewable = [one.chunk_id for one in found.values() if in_projects(where, one.project_id)]
    return ChunkWorkItemsView(
        chunks=read_chunk_work_items(
            viewable,
            records=records,
            work_refs=work_refs,
            sources=sources,
            clock=clock,
            runners=runners,
            include_comments=include_comments,
        )
    )
