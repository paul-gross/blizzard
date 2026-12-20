"""The runner-local chunk-detail pass-through proxy — read, pause, resume.

Read-only over its services (``bzh:controller-read-only``): all three routes forward to the
hub URL of the runner they are served under."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS, HubProxies
from winter_fleet.runner.api.work_ref_links import hub_work_ref_url
from winter_fleet.wire.chunk import ChunkDetail, ChunkSummary

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/chunks/{chunk_id}", response_model=ChunkDetail, responses=RELAYED_REFUSALS)
@inject_sync
def get_chunk(chunk_id: str, proxies: FromDishka[HubProxies]) -> ChunkDetail:
    """Forward a chunk's detail read to the hub — the whole aggregate, including
    transition history, artifacts, and the open escalation."""
    proxy = proxies.named("chunk-detail")
    upstream = proxy.get(f"/api/fleet/chunks/{chunk_id}")
    detail = ChunkDetail.model_validate(upstream.json())
    for ref in detail.work_refs:
        ref.web_url = hub_work_ref_url(ref.source, ref.web_url, proxy.config.hub_url)
    return detail


@router.post(
    "/chunks/{chunk_id}/pause",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
    responses=RELAYED_REFUSALS,
)
@inject_sync
def pause_chunk(chunk_id: str, proxies: FromDishka[HubProxies]) -> ChunkSummary:
    """Forward a chunk pause to the hub. ``409`` when the chunk is not in a pausable state."""
    upstream = proxies.named("chunk-detail").post(f"/api/fleet/chunks/{chunk_id}/pause")
    return ChunkSummary.model_validate(upstream.json())


@router.post(
    "/chunks/{chunk_id}/resume",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
    responses=RELAYED_REFUSALS,
)
@inject_sync
def resume_chunk(chunk_id: str, proxies: FromDishka[HubProxies]) -> ChunkSummary:
    """Forward a chunk resume to the hub."""
    upstream = proxies.named("chunk-detail").post(f"/api/fleet/chunks/{chunk_id}/resume")
    return ChunkSummary.model_validate(upstream.json())
