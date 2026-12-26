"""Chunk-dependency routes — declare and release a dependency edge between two chunks,
the operator's own control-plane surface. Release addresses the standing
edge by its ordered pair, never a minted edge id — deliberately no GET or listing route
here."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Request, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems
from winter_fleet.hub.api.access import Access, RequestAccess, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.locators import chunk_located, of_chunk
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.problem_rendering import problem_response
from winter_fleet.hub.api.usernames import username_of, username_or_none, usernames
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import AllProjects
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.chunk.dependencies import (
    DependencyService,
    DependencyWouldCloseCycle,
    DependentNotEditable,
    NoStandingDependencyToRelease,
    PrerequisiteIsEphemeral,
    PrerequisiteScope,
)
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import Chunk, DependencyEdge
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.lifecycle import IReadChunkLifecycleRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.wire.chunk import (
    ChunkDependencyDeclareRequest,
    ChunkDependencyEdgeView,
    ChunkDependencyReleaseRequest,
)

router = APIRouter(
    prefix="/api", tags=["chunk-dependencies"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


def _resolve_dependent(records: IReadChunkRecordRepository, chunk_id: str) -> Chunk:
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    return chunk


def resolve_prerequisite(
    records: IReadChunkRecordRepository, lifecycle: IReadChunkLifecycleRepository, chunk_id: str
) -> PrerequisiteScope:
    """Resolve the named prerequisite to its scope — from its chunk, or, for an id minted but since
    gone ephemeral (grouped-away or deleted), which has no chunk to load, from the id; 404 for an id
    never minted. Whether an ephemeral prerequisite is refused is ``DependencyService``'s to decide,
    under the lock."""
    chunk = records.get(chunk_id)
    if chunk is not None:
        return PrerequisiteScope(chunk_id=chunk.chunk_id)
    if lifecycle.is_ephemeral(chunk_id):
        return PrerequisiteScope(chunk_id=chunk_id)
    raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))


def _require_viewable_prerequisite(
    access: Access, records: IReadChunkRecordRepository, lifecycle: IReadChunkLifecycleRepository, chunk_id: str
) -> None:
    """``fleet:view`` where the prerequisite is. One in a project the caller does not reach answers as an unknown chunk,
    so a dependent never waits on a chunk its declarer cannot see; one they reach without the verb answers ``403``. A
    gone (grouped-away or deleted) prerequisite has no project to judge, so a caller who does not view every project is
    answered as for an unknown chunk."""
    located = chunk_located(records, chunk_id)
    if located is not None:
        access.require_seen(Permission.FLEET_VIEW, located.project_id, located.not_found)
    elif not isinstance(access.where(Permission.FLEET_VIEW), AllProjects) and lifecycle.is_ephemeral(chunk_id):
        raise access.refusing(
            ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id)), Permission.FLEET_VIEW
        )


def _resolve_standing_edge(
    dependencies: IReadChunkDependenciesRepository, dependent: Chunk, prerequisite_chunk_id: str
) -> DependencyEdge:
    """Resolve the ordered pair to the standing edge a release operates on
    (``bzh:domain-takes-objects``). Nothing about the prerequisite is read: an edge whose
    prerequisite was since deleted still releases, which is the lever that keeps blocked a
    held state rather than a dead end."""
    edge = dependencies.standing_edge(dependent.chunk_id, prerequisite_chunk_id)
    if edge is None:
        raise NoStandingDependencyToRelease(dependent.chunk_id, prerequisite_chunk_id)
    return edge


def _edge_view(edge: DependencyEdge, users: IReadUserRepository) -> ChunkDependencyEdgeView:
    """The edge's view, naming who declared and released it by their current username."""
    names = usernames(users, [edge.declared_by, edge.released_by])
    return ChunkDependencyEdgeView(
        dependency_id=edge.dependency_id,
        dependent_chunk_id=edge.dependent_chunk_id,
        prerequisite_chunk_id=edge.prerequisite_chunk_id,
        declared_at=iso_utc(edge.declared_at),
        declared_by=username_of(names, edge.declared_by),
        released_at=iso_utc(edge.released_at) if edge.released_at is not None else None,
        released_by=username_or_none(names, edge.released_by),
    )


@router.post(
    "/chunks/{chunk_id}/dependencies",
    response_model=ChunkDependencyEdgeView,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def declare_dependency(
    chunk_id: str,
    request: ChunkDependencyDeclareRequest,
    http_request: Request,
    records: FromDishka[IReadChunkRecordRepository],
    lifecycle: FromDishka[IReadChunkLifecycleRepository],
    dependencies: FromDishka[DependencyService],
    users: FromDishka[IReadUserRepository],
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
    access: RequestAccess,
) -> object:
    """Declare that CHUNK depends on ``prerequisite_chunk_id``.

    Idempotent: an already-standing pair is reported back, even past the dependent's window or once the
    prerequisite goes ephemeral. 404 for an unknown or concurrently deleted dependent or prerequisite;
    409 for a dependent past its window, a cycle the edge would close, or an ephemeral prerequisite. A prerequisite
    the caller cannot view (``fleet:view`` where it is) answers as an unknown chunk."""
    dependent = _resolve_dependent(records, chunk_id)
    _require_viewable_prerequisite(access, records, lifecycle, request.prerequisite_chunk_id)
    prerequisite = resolve_prerequisite(records, lifecycle, request.prerequisite_chunk_id)
    try:
        edge = dependencies.declare(dependent, prerequisite, by=identity.principal())
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except DependentNotEditable as exc:
        return problem_response(
            problems.dependent_not_editable_problem(exc.chunk_id, exc.status, instance=http_request.url.path),
        )
    except DependencyWouldCloseCycle as exc:
        raise ProblemHTTPException(
            partial(problems.dependency_would_close_cycle_problem, exc.dependent_chunk_id, exc.prerequisite_chunk_id)
        ) from exc
    except PrerequisiteIsEphemeral as exc:
        raise ProblemHTTPException(partial(problems.prerequisite_ephemeral_problem, exc.chunk_id)) from exc
    return _edge_view(edge, users)


@router.post(
    "/chunks/{chunk_id}/dependencies/release",
    response_model=ChunkDependencyEdgeView,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def release_dependency(
    chunk_id: str,
    request: ChunkDependencyReleaseRequest,
    records: FromDishka[IReadChunkRecordRepository],
    edges: FromDishka[IReadChunkDependenciesRepository],
    dependencies: FromDishka[DependencyService],
    users: FromDishka[IReadUserRepository],
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
    access: RequestAccess,
) -> object:
    """Release CHUNK's standing dependency on ``prerequisite_chunk_id``
    — recorded, never deleted. Admitted whenever the edge stands, whatever the
    prerequisite's own state. 404 for an unknown dependent; 409 when no edge stands, and for a prerequisite in a
    project the caller does not reach, as for an unknown one."""
    dependent = _resolve_dependent(records, chunk_id)
    hidden = chunk_located(records, request.prerequisite_chunk_id)
    if hidden is not None and not access.sees(hidden.project_id):
        raise access.refusing(
            ProblemHTTPException(
                partial(problems.no_standing_dependency_problem, dependent.chunk_id, request.prerequisite_chunk_id)
            )
        )
    try:
        edge = _resolve_standing_edge(edges, dependent, request.prerequisite_chunk_id)
        released = dependencies.release(edge, dependent=dependent, by=identity.principal())
    except NoStandingDependencyToRelease as exc:
        raise ProblemHTTPException(
            partial(problems.no_standing_dependency_problem, exc.dependent_chunk_id, exc.prerequisite_chunk_id)
        ) from exc
    return _edge_view(released, users)
