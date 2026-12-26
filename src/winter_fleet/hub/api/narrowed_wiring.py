"""The chunk and flow views of one request, assembled over its narrowed reads for the caller they were opened
for."""

# No postponed annotations here: FastAPI reads the nested dependencies' annotations at runtime.
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.api.chunk_audience import ChunkAudience, Confined
from winter_fleet.hub.api.chunk_detail import ChunkDetailLoader
from winter_fleet.hub.api.chunk_views import ChunkViewAssembler
from winter_fleet.hub.api.flow_places import FlowLineReads
from winter_fleet.hub.api.narrowed import Viewed, narrowed
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.scopes.narrowed import NarrowedReads
from winter_fleet.hub.tenancy import AllProjects


def audience_of(reads: NarrowedReads) -> ChunkAudience:
    """The caller ``reads`` was opened for."""
    ports, projects = reads.chunk_views, reads.scope.projects
    confined = (
        None
        if ports.hidden is None or isinstance(projects, AllProjects)
        else Confined(projects, ports.records, ports.hidden)
    )
    return ChunkAudience(names_runners=reads.tenant_view, confined=confined)


def _lines(reads: NarrowedReads, clock: IClock) -> FlowLineReads:
    ports = reads.chunk_views
    line = ports.line
    return FlowLineReads(line.flows, line.flow_views, line.lines, ports.repositories, clock, audience_of(reads))


def _views(reads: NarrowedReads, clock: IClock) -> ChunkViewAssembler:
    ports = reads.chunk_views
    return ChunkViewAssembler(
        facts=ports.facts,
        route=ports.route,
        holders=ports.holders,
        artifacts=ports.artifacts,
        dependencies=ports.dependencies,
        graphs=ports.graphs,
        urgency_reading=ports.urgencies,
        projects=ports.projects,
        repo_configs=ports.repo_configs,
        chunk_targets=ports.targets,
        commit_links=ports.commit_links,
        registry=ports.runners,
        work_sources=ports.work_sources,
        flows=ports.flows,
        lines=_lines(reads, clock),
        audience=audience_of(reads),
    )


@inject_sync
def viewed_lines(reads: Viewed, clock: FromDishka[IClock]) -> FlowLineReads:
    return _lines(reads, clock)


@inject_sync
def viewed_chunks(reads: Viewed, clock: FromDishka[IClock]) -> ChunkViewAssembler:
    return _views(reads, clock)


@inject_sync
def controlled_chunks(
    reads: Annotated[NarrowedReads, Depends(narrowed(Permission.CHUNK_CONTROL))], clock: FromDishka[IClock]
) -> ChunkViewAssembler:
    return _views(reads, clock)


@inject_sync
def viewed_chunk_detail(
    reads: Viewed, users: FromDishka[IReadUserRepository], clock: FromDishka[IClock]
) -> ChunkDetailLoader:
    ports = reads.chunk_views
    return ChunkDetailLoader(
        units=ports.units,
        records=ports.records,
        facts=ports.facts,
        dependencies=ports.dependencies,
        holders=ports.holders,
        route=ports.route,
        artifacts=ports.artifacts,
        decisions=ports.decisions,
        questions=ports.questions,
        runner_requeues=ports.runner_requeues,
        graphs=ports.graphs,
        urgency_reading=ports.urgencies,
        projects=ports.projects,
        repo_configs=ports.repo_configs,
        chunk_targets=ports.targets,
        commit_links=ports.commit_links,
        registry=ports.runners,
        work_sources=ports.work_sources,
        flows=ports.flows,
        flow_views=ports.flow_views,
        lines=_lines(reads, clock),
        node_defaults=ports.node_defaults,
        users=users,
        audience=audience_of(reads),
    )


#: The lines waiting to land, for the request's viewer.
ViewedLines = Annotated[FlowLineReads, Depends(viewed_lines)]
#: Chunk views for the request's viewer.
ViewedChunks = Annotated[ChunkViewAssembler, Depends(viewed_chunks)]
#: Chunk views a chunk's control verb answers with.
ControlledChunks = Annotated[ChunkViewAssembler, Depends(controlled_chunks)]
#: One chunk's detail for the request's viewer.
ViewedChunkDetail = Annotated[ChunkDetailLoader, Depends(viewed_chunk_detail)]
