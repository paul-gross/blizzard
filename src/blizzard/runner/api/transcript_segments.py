"""The runner-plane, chunk-scoped transcript segment routes — a chunk's segment index and one
segment's content by id. Runner-local only: both resolve through :class:`TranscriptService`,
never calling the hub."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.exceptions import HTTPException

from blizzard.foundation.instants import iso_utc
from blizzard.runner.api.transcript_rendering import turn_view
from blizzard.runner.harness.registry import UnavailableHarnessError, UnknownHarnessError
from blizzard.runner.transcripts.home import ResolvedSegmentContent
from blizzard.runner.transcripts.ledger import TranscriptSegmentState
from blizzard.runner.transcripts.service import TranscriptService
from blizzard.wire.transcript_segment import (
    TranscriptSegmentContentView,
    TranscriptSegmentIndexEntry,
    TranscriptSegmentIndexView,
)

router = APIRouter(prefix="/api", tags=["runner"])


def _index_entry(row: TranscriptSegmentState) -> TranscriptSegmentIndexEntry:
    # Segment-relative, gapless indexing restarts at 0 for every segment:
    # `shipped_turns` is this segment's own running count, so it doubles as `turn_range_end`.
    return TranscriptSegmentIndexEntry(
        segment_id=row.segment_id,
        node_id=row.node_id,
        epoch=row.epoch,
        spawn_generation=row.generation,
        turn_range_start=0,
        turn_range_end=row.shipped_turns,
        final=row.final,
        truncated=row.truncated,
        byte_count=row.shipped_bytes,
        harness_id=row.harness_id,
        normalizer_version=row.normalizer_version,
        harness_version=row.harness_version,
        received_at=iso_utc(row.stamped_at),
    )


def _content_view(segment_id: str, content: ResolvedSegmentContent) -> TranscriptSegmentContentView:
    return TranscriptSegmentContentView(
        segment_id=segment_id,
        final=content.final,
        truncated=content.truncated,
        turns=[turn_view(turn) for turn in content.turns],
    )


@router.get("/chunks/{chunk_id}/transcripts", response_model=TranscriptSegmentIndexView)
@inject_sync
def list_transcript_segments(chunk_id: str, service: FromDishka[TranscriptService]) -> TranscriptSegmentIndexView:
    """The chunk's segment index, straight off the local ledger — metadata and byte counts
    only, never turns. A chunk this runner never held a lease for returns ``[]``."""
    segments = service.segments_for_chunk(chunk_id)
    return TranscriptSegmentIndexView(chunk_id=chunk_id, segments=[_index_entry(row) for row in segments])


@router.get(
    "/chunks/{chunk_id}/transcripts/{segment_id}",
    response_model=TranscriptSegmentContentView,
    responses={503: {"description": "The recorded harness owner is unavailable."}},
)
@inject_sync
def get_transcript_segment(
    chunk_id: str, segment_id: str, service: FromDishka[TranscriptService]
) -> TranscriptSegmentContentView:
    """One segment's turns, local-only — 404 iff absent; 503 iff its owner is unavailable."""
    try:
        content = service.segment_content(chunk_id, segment_id)
    except (UnknownHarnessError, UnavailableHarnessError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    if content is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown segment {segment_id}")
    return _content_view(segment_id, content)
