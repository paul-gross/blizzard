"""The envelope-less usage fallback reads only its own generation's boundary-to-tail range
— never the whole session, which would re-sum an earlier generation's
already-recorded tokens."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from tests.support.runner_fakes import (
    FakeHarness,
    FakeProvider,
    FakeTranscriptSource,
    SqlAlchemyRunnerStore,
    make_store,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import USAGE_RECORDED
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.transcript import TranscriptPosition
from winter_fleet.runner.harness.usage import UsageSample
from winter_fleet.runner.leases.internal.worker_stdout_files import WorkerStdoutFiles
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.transcripts.invocation_boundaries import InvocationBoundaryKind
from winter_fleet.runner.usage.recorder import UsageRecorder, UsageRecorderHarnesses

_NOW = datetime(2026, 9, 18, 12, 0, 0, tzinfo=UTC)
_SESSION_ID = "range-recovery-session"
_CHUNK_ID = "ch_a"
_NODE_ID = "nd_build"


def _usage_payloads_by_lease(store: SqlAlchemyRunnerStore):
    return {b.lease_id: json.loads(b.payload) for b in store.pending_outbound() if b.kind == USAGE_RECORDED}


def _seed_lease(store: SqlAlchemyRunnerStore) -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_a",
                chunk_id=_CHUNK_ID,
                graph_id="gr_1",
                node_id=_NODE_ID,
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )


def _recorder(store: SqlAlchemyRunnerStore, registry: UsageRecorderHarnesses) -> UsageRecorder:
    return UsageRecorder(
        leases=store,
        usage=store,
        clock=FixedClock(_NOW),
        worker_files=WorkerStdoutFiles("", store),  # "" — no envelope ever survives
        workspaces=single_workspace(FakeProvider({})),
        harnesses=registry,
        invocation_boundaries=store,
        transcripts_wired=True,
    )


def test_a_later_generations_recovery_range_excludes_an_earlier_generations_tokens(tmp_path: Path) -> None:
    """Two generations, each opened its own boundary, each with no surviving stdout
    envelope: generation 2's range read must start at ITS OWN boundary — the tail
    generation 1 left — never at the session's beginning, re-summing generation 1's lines."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    source = FakeTranscriptSource(lines_by_session={_SESSION_ID: ["a usage-bearing line"]})
    sample = UsageSample(
        kind="spawn",
        model="m",
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=None,
    )
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_usage=sample, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    # Generation 1: a fresh session's spawn boundary opens on the beginning sentinel.
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="spawn",
        start_position=None,
        opened_at=_NOW,
    )
    source.script_tail_position(_SESSION_ID, TranscriptPosition("tail-after-gen-1"))
    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    # Generation 2: a resume opened its own boundary at generation 1's own tail — the
    # range this generation's recovery must be scoped to.
    store.record_spawn(
        "lease_a",
        pid=2,
        process_start_time="start-2",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=2,
        kind="resume",
        start_position="tail-after-gen-1",
        opened_at=_NOW,
    )
    source.script_tail_position(_SESSION_ID, TranscriptPosition("tail-after-gen-2"))
    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    assert source.read_raw_lines_calls == [
        (_SESSION_ID, None, TranscriptPosition("tail-after-gen-1")),
        (_SESSION_ID, TranscriptPosition("tail-after-gen-1"), TranscriptPosition("tail-after-gen-2")),
    ]
    # Each generation's own boundary-scoped read produced its own recorded fact — two
    # facts, one per generation, never one call re-summing what the other already recorded.
    assert [b.kind for b in store.pending_outbound()] == ["lease.minted", USAGE_RECORDED, USAGE_RECORDED]


def test_no_boundary_for_this_generation_records_no_sample_and_reads_no_transcript(tmp_path: Path) -> None:
    """A lease that predates the invocation-boundary write (or a store answering ``None``)
    must not fall through to the old whole-session read — no boundary, no sample, no read."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    # No `record_boundary_open` call at all — the pre-Phase-2 shape.
    source = FakeTranscriptSource(lines_by_session={_SESSION_ID: ["would-be-whole-session-line"]})
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    assert source.read_raw_lines_calls == []
    assert _usage_payloads_by_lease(store) == {}


def test_a_boundary_with_no_start_position_reads_from_the_beginning(tmp_path: Path) -> None:
    """``start_position is None`` is the fresh-session beginning sentinel, not a failure —
    ``read_raw_lines`` is still called, with ``start=None``."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="spawn",
        start_position=None,
        opened_at=_NOW,
    )
    source = FakeTranscriptSource(
        lines_by_session={_SESSION_ID: ["a line"]},
        tail_positions_by_session={_SESSION_ID: TranscriptPosition("tail-1")},
    )
    sample = UsageSample(
        kind="spawn",
        model="m",
        input_tokens=7,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=None,
    )
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_usage=sample, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    assert source.read_raw_lines_calls == [(_SESSION_ID, None, TranscriptPosition("tail-1"))]
    assert _usage_payloads_by_lease(store)["lease_a"]["input_tokens"] == 7


def test_a_nudge_opened_boundary_still_recovers_a_resume_labeled_generation(tmp_path: Path) -> None:
    """A generation whose worker-starting boundary was opened under ``kind="nudge"`` still
    recovers, even though `record_worker`'s own usage-kind label for it reads ``"resume"``
    — a usage-accounting label, never a reliable pointer to the boundary that opened it."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    session = SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID)
    # Two spawn rows — `lease_generation` reads 2, so `record_worker`'s own usage-kind
    # label reads "resume" — the boundary that actually started it is "nudge", not "resume".
    store.record_spawn("lease_a", pid=1, process_start_time="start-1", session=session, spawned_at=_NOW)
    store.record_spawn("lease_a", pid=2, process_start_time="start-2", session=session, spawned_at=_NOW)
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=2,
        kind="nudge",
        start_position="tail-after-gen-1",
        opened_at=_NOW,
    )
    source = FakeTranscriptSource(
        lines_by_session={_SESSION_ID: ["a line"]},
        tail_positions_by_session={_SESSION_ID: TranscriptPosition("tail-after-gen-2")},
    )
    sample = UsageSample(
        kind="resume",
        model="m",
        input_tokens=42,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=None,
    )
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_usage=sample, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    assert source.read_raw_lines_calls == [
        (_SESSION_ID, TranscriptPosition("tail-after-gen-1"), TranscriptPosition("tail-after-gen-2"))
    ]
    assert _usage_payloads_by_lease(store)["lease_a"]["input_tokens"] == 42


def test_a_worker_boundary_with_an_unreadable_start_records_no_sample_and_reads_no_transcript(
    tmp_path: Path,
) -> None:
    """``start_unreadable=True`` must never be treated as "read from zero" — a transient tail
    read failure on a RESUME/JUDGE/NUDGE boundary is never a stand-in for the fresh-session
    sentinel."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="resume",
        start_position=None,
        start_unreadable=True,
        opened_at=_NOW,
    )
    source = FakeTranscriptSource(lines_by_session={_SESSION_ID: ["would-be-whole-session-line"]})
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    assert source.read_raw_lines_calls == []
    assert _usage_payloads_by_lease(store) == {}


def test_a_readable_judge_boundary_caps_the_worker_sample_at_its_own_start(
    tmp_path: Path,
) -> None:
    """The companion, positive case: a judge boundary that DID read its own start caps the
    worker's own range read there — its own later turns never bleed into the worker's sum."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="spawn",
        start_position=None,
        opened_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="judge",
        start_position="tail-at-judge",
        opened_at=_NOW,
    )
    source = FakeTranscriptSource(
        lines_by_session={_SESSION_ID: ["a line"]},
        tail_positions_by_session={_SESSION_ID: TranscriptPosition("tail-now")},
    )
    sample = UsageSample(
        kind="spawn",
        model="m",
        input_tokens=5,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=None,
    )
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_usage=sample, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    # Capped at the judge's own start — never the raw tail (`tail-now`), which would bleed
    # the judge's own later turns into the worker's own fallback sum.
    assert source.read_raw_lines_calls == [(_SESSION_ID, None, TranscriptPosition("tail-at-judge"))]
    assert _usage_payloads_by_lease(store)["lease_a"]["input_tokens"] == 5


def test_an_advanced_judge_range_starts_at_the_advance_and_the_worker_range_ends_at_the_marker(
    tmp_path: Path,
) -> None:
    """A park-resume advances the standing judge boundary: the judge's own range starts at the
    advance, so a fresh classification never re-reads the stale signal, while the worker's
    range still ends where the judge actually started — the marker."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    kinds: list[tuple[InvocationBoundaryKind, str | None]] = [("spawn", None), ("judge", "tail-at-judge")]
    for kind, position in kinds:
        store.record_boundary_open(
            lease_id="lease_a",
            chunk_id=_CHUNK_ID,
            node_id=_NODE_ID,
            epoch=1,
            generation=1,
            kind=kind,
            start_position=position,
            opened_at=_NOW,
        )
    store.record_boundary_advance(
        lease_id="lease_a",
        generation=1,
        kind="judge",
        superseded_invocation="el-1",
        start_position="tail-at-advance",
        advanced_at=_NOW,
    )
    source = FakeTranscriptSource(
        lines_by_session={_SESSION_ID: ["a line"]},
        tail_positions_by_session={_SESSION_ID: TranscriptPosition("tail-now")},
    )
    sample = UsageSample(
        kind="spawn",
        model="m",
        input_tokens=5,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=None,
    )
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_usage=sample, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.judge_transcript_lines(lease_a, [], generation=1)
    recorder.worker_transcript_lines(lease_a, [], generation=1)

    assert source.read_raw_lines_calls == [
        (_SESSION_ID, TranscriptPosition("tail-at-advance"), TranscriptPosition("tail-now")),
        (_SESSION_ID, None, TranscriptPosition("tail-at-judge")),
    ]


def test_a_judge_boundary_with_an_unreadable_start_skips_the_worker_sample_entirely(
    tmp_path: Path,
) -> None:
    """A judge boundary exists but its own start could not be read: falling back to "tail
    right now" would risk the judge's own later turns bleeding into the worker's own sum —
    skip the sample instead."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="spawn",
        start_position=None,
        opened_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="judge",
        start_position=None,
        start_unreadable=True,
        opened_at=_NOW,
    )
    source = FakeTranscriptSource(
        lines_by_session={_SESSION_ID: ["would-be-whole-session-line"]},
        tail_positions_by_session={_SESSION_ID: TranscriptPosition("tail-now")},
    )
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)

    lease_a = store.active_lease("lease_a")
    assert lease_a is not None
    recorder.record_worker(lease_a, bindings=[])

    assert source.read_raw_lines_calls == []
    assert _usage_payloads_by_lease(store) == {}


def test_a_recorded_boundary_advance_moves_the_judge_range_start_and_leaves_the_marker(
    tmp_path: Path,
) -> None:
    """A recorded advance of a generation's judge boundary moves where its judge transcript
    range starts, while the standing ``(lease, generation, "judge")`` marker keeps its own
    first start position — a fresh elicitation never re-reads a limited one's turn."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    store.record_spawn(
        "lease_a",
        pid=1,
        process_start_time="start-1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, _SESSION_ID),
        spawned_at=_NOW,
    )
    store.record_boundary_open(
        lease_id="lease_a",
        chunk_id=_CHUNK_ID,
        node_id=_NODE_ID,
        epoch=1,
        generation=1,
        kind="judge",
        start_position="tail-at-first-judge",
        opened_at=_NOW,
    )
    source = FakeTranscriptSource(
        lines_by_session={_SESSION_ID: ["a line"]},
        tail_positions_by_session={_SESSION_ID: TranscriptPosition("tail-now")},
    )
    handle = WorkerHandle(session_id="unused", pid=0, process_start_time="0", pgid=0)
    harness = FakeHarness(handle=handle, verdict=None, transcript_source=source)
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    recorder = _recorder(store, registry)
    lease_a = store.active_lease("lease_a")
    assert lease_a is not None

    recorder.judge_transcript_lines(lease_a, bindings=[], generation=1)
    assert source.read_raw_lines_calls == [
        (_SESSION_ID, TranscriptPosition("tail-at-first-judge"), TranscriptPosition("tail-now"))
    ]

    # A second row is never minted for the same (lease, generation, "judge") — this call
    # reuses the standing marker and appends an advance past the limited elicitation's own turn.
    store.record_boundary_advance(
        lease_id="lease_a",
        generation=1,
        kind="judge",
        superseded_invocation="el-limited",
        start_position="tail-after-limited-elicitation",
        advanced_at=_NOW,
    )
    marker = store.boundary("lease_a", 1, "judge")
    assert marker is not None
    assert marker.start_position == "tail-at-first-judge"

    recorder.judge_transcript_lines(lease_a, bindings=[], generation=1)
    assert source.read_raw_lines_calls[-1] == (
        _SESSION_ID,
        TranscriptPosition("tail-after-limited-elicitation"),
        TranscriptPosition("tail-now"),
    )
