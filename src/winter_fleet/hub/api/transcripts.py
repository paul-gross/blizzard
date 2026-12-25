"""Transcript-segment routes — the operator-plane discovery/content reads,
plus the wire<->domain rendering the fleet router's ingest and lease-read routes share.
The discovery route returns segment metadata and byte counts only —
never turn content — so a caller must hold a ``segment_id`` from it before the content
route answers anything. Gated on :attr:`~winter_fleet.hub.auth.permissions.Permission.TRANSCRIPT_READ`."""

from __future__ import annotations

import json
from functools import partial

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends
from pydantic import TypeAdapter

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems, problems_runners
from winter_fleet.hub.api.access import gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.locators import of_chunk
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.observability.transcripts import (
    IReadTranscriptSegments,
    SegmentRecordContent,
    SegmentSummary,
    TranscriptIngestResult,
    TranscriptSlice,
    records_final,
    records_truncated,
    stored_turns,
)
from winter_fleet.wire.transcript_segment import (
    LeaseTranscriptView,
    TranscriptSegmentAck,
    TranscriptSegmentContentView,
    TranscriptSegmentIndexEntry,
    TranscriptSegmentIndexView,
    TranscriptSegmentRecord,
    TurnSegmentView,
)

router = APIRouter(
    prefix="/api", tags=["transcripts"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


# --- wire <-> domain rendering, shared with the fleet router's ingest route -----


def to_domain_record(record: TranscriptSegmentRecord, *, runner_id: str) -> TranscriptSlice:
    """The wire ingest record, store-shaped, its turns serialized once here — the text
    :attr:`~winter_fleet.hub.domain.observability.transcripts.TranscriptSlice.byte_count` measures."""
    turns_json = json.dumps([turn.model_dump(mode="json") for turn in record.turns])
    return TranscriptSlice(
        segment_id=record.segment_id,
        chunk_id=record.chunk_id,
        node_id=record.node_id,
        epoch=record.epoch,
        spawn_generation=record.spawn_generation,
        runner_id=runner_id,
        turn_range_start=record.turn_range_start,
        turn_range_end=record.turn_range_end,
        final=record.final,
        harness_id=record.harness_id,
        normalizer_version=record.normalizer_version,
        harness_version=record.harness_version,
        model=record.model,
        effort=record.effort,
        spawn_cwd=record.spawn_cwd,
        record_truncated=record.record_truncated,
        supersedes=record.supersedes,
        turns_json=turns_json,
    )


def to_ack(runner_id: str, result: TranscriptIngestResult) -> TranscriptSegmentAck:
    return TranscriptSegmentAck(
        runner_id=runner_id,
        high_water=result.high_water,
        applied=result.applied,
        already_applied=result.already_applied,
        capped=result.capped,
        refused=result.refused,
    )


def _index_entry(row: SegmentSummary) -> TranscriptSegmentIndexEntry:
    return TranscriptSegmentIndexEntry(
        segment_id=row.segment_id,
        node_id=row.node_id,
        epoch=row.epoch,
        spawn_generation=row.spawn_generation,
        turn_range_start=row.turn_range_start,
        turn_range_end=row.turn_range_end,
        final=row.final,
        truncated=row.truncated,
        byte_count=row.byte_count,
        harness_id=row.harness_id,
        normalizer_version=row.normalizer_version,
        harness_version=row.harness_version,
        received_at=iso_utc(row.received_at),
    )


#: Validates a stored record's text straight into views — no intermediate dicts — while still filling the defaults
#: a row stored before a field existed relies on.
_TURNS_ADAPTER: TypeAdapter[list[TurnSegmentView]] = TypeAdapter(list[TurnSegmentView])


def _rendered_turns(records: list[SegmentRecordContent]) -> tuple[list[TurnSegmentView], bool, bool]:
    """Turns concatenated across stored records, in record order, plus the fold both
    :func:`content_view` and :func:`lease_content_view` share: ``final`` true iff any
    record closed its segment out, ``truncated`` true iff any record lost turns."""
    turns = [turn for turns_json in stored_turns(records) for turn in _TURNS_ADAPTER.validate_json(turns_json)]
    return turns, records_final(records), records_truncated(records)


def content_view(segment_id: str, records: list[SegmentRecordContent]) -> TranscriptSegmentContentView:
    turns, final, truncated = _rendered_turns(records)
    return TranscriptSegmentContentView(segment_id=segment_id, final=final, truncated=truncated, turns=turns)


def lease_content_view(
    chunk_id: str, node_id: str, epoch: int, records: list[SegmentRecordContent]
) -> LeaseTranscriptView:
    """:func:`_rendered_turns` over a lease's full record set. ``index`` is
    renumbered across the whole read: a segment's own is producer-minted and generation-local,
    so concatenating a lease's generations would otherwise restart it at zero mid-list."""
    turns, _final, truncated = _rendered_turns(records)
    renumbered = [turn.model_copy(update={"index": i}) for i, turn in enumerate(turns)]
    return LeaseTranscriptView(chunk_id=chunk_id, node_id=node_id, epoch=epoch, truncated=truncated, turns=renumbered)


# --- operator-plane routes ------------------------------------------------------


@router.get(
    "/chunks/{chunk_id}/transcripts",
    response_model=TranscriptSegmentIndexView,
    dependencies=[Depends(gate(Permission.TRANSCRIPT_READ, at=of_chunk))],
)
@inject_sync
def list_transcript_segments(
    chunk_id: str, records: FromDishka[IReadChunkRecordRepository], transcripts: FromDishka[IReadTranscriptSegments]
) -> TranscriptSegmentIndexView:
    """The chunk's segment index — metadata and byte counts only, never turns."""
    if records.get(chunk_id) is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    rows = transcripts.segments_for_chunk(chunk_id)
    return TranscriptSegmentIndexView(chunk_id=chunk_id, segments=[_index_entry(row) for row in rows])


@router.get(
    "/chunks/{chunk_id}/transcripts/{segment_id}",
    response_model=TranscriptSegmentContentView,
    dependencies=[Depends(gate(Permission.TRANSCRIPT_READ, at=of_chunk))],
)
@inject_sync
def get_transcript_segment(
    chunk_id: str,
    segment_id: str,
    records: FromDishka[IReadChunkRecordRepository],
    transcripts: FromDishka[IReadTranscriptSegments],
) -> TranscriptSegmentContentView:
    """One segment's decompressed turns, concatenated across its stored records in
    turn-range order — the lazy per-segment content read."""
    if records.get(chunk_id) is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    stored = transcripts.records_for_segment(chunk_id, segment_id)
    if not stored:
        raise ProblemHTTPException(partial(problems_runners.transcript_segment_not_found_problem, segment_id))
    return content_view(segment_id, stored)
