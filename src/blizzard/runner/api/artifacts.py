"""A worker's read of its own node-step artifacts, its graph mint's baked-in declarations, and
blizzard's published system-artifact set; ``:path`` captures a slash in a name verbatim. Graph
scope answers from the runner's own pinned-mint mirror; node and system scope proxy through the
hub on every call (``bzh:graph-scope-reads-local``, ``bzh:system-scope-reads-live``).
Authorization resolves before any source is consulted."""

from __future__ import annotations

from urllib.parse import quote

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request, status
from fastapi.exceptions import HTTPException

from blizzard.foundation.artifacts import ArtifactKind, ArtifactScope
from blizzard.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies, HubProxy, UpstreamRefusal
from blizzard.runner.api.lease_scope import authorize_lease
from blizzard.runner.api.lease_token import presented_lease_token
from blizzard.runner.api.wiring import not_wired
from blizzard.runner.auth.tokens import IReadTokenRepository
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.lifecycle.artifacts import (
    ArtifactAmbiguous,
    ArtifactEpochNotHeld,
    ArtifactNotFound,
    ArtifactRead,
    ArtifactReadContradiction,
    IReadGraphArtifactRepository,
    refuse_epochs_outside_node,
    series_newest_first,
)
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository
from blizzard.runner.store_label import RUNNER_STORE
from blizzard.wire.chunk import ArtifactView
from blizzard.wire.chunk_artifacts import ChunkArtifactsSource
from blizzard.wire.envelope import EnvelopeArtifact, WorkerArtifact
from blizzard.wire.system_artifact import SYSTEM_ARTIFACT_NOT_FOUND

router = APIRouter(prefix="/api", tags=["runner"])


def _node_row(artifact: EnvelopeArtifact | ArtifactView) -> WorkerArtifact:
    return WorkerArtifact(
        scope=ArtifactScope.NODE,
        name=artifact.name,
        kind=artifact.kind,
        node_name=artifact.node_name,
        epoch=artifact.epoch,
        repo=artifact.repo,
        branch_name=artifact.branch_name,
        commit_hash=artifact.commit_hash,
        content=artifact.content,
    )


def _graph_rows(graph_id: str, graph_artifacts: IReadGraphArtifactRepository | None) -> list[WorkerArtifact]:
    """This lease's pinned mint's graph-scoped declarations, store-read only — never the hub."""
    if graph_artifacts is None:
        raise not_wired(RUNNER_STORE)
    return [
        WorkerArtifact(scope=ArtifactScope.GRAPH, name=r.name, kind=r.kind, content=r.content)
        for r in graph_artifacts.graph_artifacts_for_graph(graph_id)
    ]


def _graph_hit(graph_id: str, name: str, graph_artifacts: IReadGraphArtifactRepository | None) -> WorkerArtifact | None:
    return next((row for row in _graph_rows(graph_id, graph_artifacts) if row.name == name), None)


def _system_rows(hub: HubProxy) -> list[WorkerArtifact]:
    """The published system-artifact set (``ArtifactScope.SYSTEM``) — a hub-proxied forward
    on every call, never a runner-local answer (``bzh:system-scope-reads-live``)."""
    upstream = hub.get("/api/fleet/system-artifacts")
    return [
        WorkerArtifact(scope=ArtifactScope.SYSTEM, name=item["name"], kind=ArtifactKind.ASSET, content=item["content"])
        for item in upstream.json()
    ]


def _system_hit(name: str, hub: HubProxy) -> WorkerArtifact | None:
    """One system artifact by name, or ``None`` on a genuine miss — any other upstream
    failure (unreachable, non-404 status) propagates rather than reading as "not found"."""
    try:
        upstream = hub.get(f"/api/fleet/system-artifacts/{quote(name, safe='/')}")
    except UpstreamRefusal as exc:
        # A hub before problem details answers the miss with no ``type``; any other typed 404 is not a miss.
        if exc.problem_type in (SYSTEM_ARTIFACT_NOT_FOUND, None) and exc.status_code == status.HTTP_404_NOT_FOUND:
            return None
        raise
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND and not isinstance(exc, UpstreamRefusal):
            return None
        raise
    body = upstream.json()
    return WorkerArtifact(
        scope=ArtifactScope.SYSTEM, name=body["name"], kind=ArtifactKind.ASSET, content=body["content"]
    )


def _node_series(chunk_id: str, hub: HubProxy, *, every_epoch: bool) -> list[WorkerArtifact]:
    """One chunk's node-scope artifacts, read through the layered forward to the hub: the newest entry of each series,
    as the chunk's envelope carries them, or — ``every_epoch`` — every entry, from the hub's chunk detail."""
    if every_epoch:
        upstream = hub.get(f"/api/fleet/chunks/{chunk_id}", chunk_id=chunk_id)
        source = ChunkArtifactsSource.model_validate(upstream.json())
        return [_node_row(a) for a in series_newest_first(source.artifacts)]
    upstream = hub.get(f"/api/fleet/chunks/{chunk_id}/artifacts", chunk_id=chunk_id)
    return [_node_row(EnvelopeArtifact.model_validate(a)) for a in upstream.json()]


def _named(rows: list[WorkerArtifact], name: str, *, node: str | None) -> list[WorkerArtifact]:
    matches = [a for a in rows if a.name == name]
    return matches if node is None else [a for a in matches if a.node_name == node]


@router.get("/leases/{lease_id}/artifacts", response_model=list[WorkerArtifact], responses=RELAYED_REFUSALS)
@inject_sync
def list_artifacts(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    graph_artifacts: FromDishka[IReadGraphArtifactRepository | None],
    proxies: FromDishka[HubProxies],
    scope: ArtifactScope | None = None,
    all_epochs: bool = False,
) -> list[WorkerArtifact]:
    """The worker's own artifacts — every node-step input resolved latest-by-epoch, the graph
    mint's own baked-in declarations, and blizzard's published system-artifact set, all
    kind-discriminated. ``scope`` narrows to one; omitted, all three are read. ``scope=graph``
    never reaches the hub; ``scope=system`` always does. ``all_epochs`` includes each node-scope
    series' superseded epochs, newest first; with ``scope=graph``/``scope=system`` it is ``400``."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    if all_epochs:
        try:
            refuse_epochs_outside_node(scope)
        except ArtifactReadContradiction as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if scope is ArtifactScope.GRAPH:
        return _graph_rows(lease.graph_id, graph_artifacts)
    if scope is ArtifactScope.SYSTEM:
        return _system_rows(proxies.named("artifacts"))
    hub = proxies.named("artifacts")
    node_rows = _node_series(lease.chunk_id, hub, every_epoch=all_epochs)
    if scope is ArtifactScope.NODE:
        return node_rows
    return node_rows + _graph_rows(lease.graph_id, graph_artifacts) + _system_rows(hub)


@router.get("/leases/{lease_id}/artifacts/{name:path}", response_model=WorkerArtifact, responses=RELAYED_REFUSALS)
@inject_sync
def get_artifact(
    lease_id: str,
    name: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    graph_artifacts: FromDishka[IReadGraphArtifactRepository | None],
    proxies: FromDishka[HubProxies],
    node: str | None = None,
    scope: ArtifactScope | None = None,
    epoch: int | None = None,
) -> WorkerArtifact:
    """One artifact by name, the newest entry unless ``epoch`` names one, optionally narrowed by
    ``scope`` and ``node``. ``404`` when nothing matches, naming the held epochs when the series
    lacks ``epoch``; ``400`` for ``node`` or ``epoch`` with a graph or system scope; ``409`` for a
    name colliding across scopes, naming them."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    read = ArtifactRead(name=name, graph_id=lease.graph_id, node=node, scope=scope, epoch=epoch)
    try:
        read.validate()
    except ArtifactReadContradiction as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    candidates: list[WorkerArtifact] = []
    if read.searches_node():
        series = _node_series(lease.chunk_id, proxies.named("artifacts"), every_epoch=epoch is not None)
        candidates += _named(series, name, node=node)
    if read.searches_graph() and (graph_hit := _graph_hit(lease.graph_id, name, graph_artifacts)) is not None:
        candidates.append(graph_hit)
    if read.searches_system() and (system_hit := _system_hit(name, proxies.named("artifacts"))) is not None:
        candidates.append(system_hit)
    try:
        return read.resolve(candidates)
    except (ArtifactNotFound, ArtifactEpochNotHeld) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ArtifactAmbiguous as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
