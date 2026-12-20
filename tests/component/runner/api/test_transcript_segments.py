"""The runner-plane, chunk-scoped transcript segment routes — ``GET /api/chunks/{chunk_id}/transcripts``
and ``GET .../transcripts/{segment_id}`` (runner-node-grouped-transcripts). Exercised over a
real store via ``TestClient``, with a fake ``IReadTranscriptRepository`` standing in for the filesystem
and an ``IReadArchivedTranscriptRepository`` that raises on any call — a route reaching the hub at all
fails the test outright, proving the local-only claim rather than merely asserting an empty call log
afterward."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    FakeProvider,
    SqlAlchemyRunnerStore,
    StaticTranscriptRepositoryResolver,
    make_store,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from tests.support.scaffolding import assert_all_timestamps_utc
from tests.support.spawn_records import record_spawn_in_unit
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import UnavailableHarnessError
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.transcripts.archived_repository import ArchivedTranscript
from winter_fleet.runner.transcripts.repository import Transcript, Turn
from winter_fleet.runner.transcripts.service import TranscriptService
from winter_fleet.wire.transcript_segment import TRANSCRIPT_OWNER_UNAVAILABLE, TRANSCRIPT_SEGMENT_NOT_FOUND

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


class FakeTranscriptRepository:
    """An in-process ``IReadTranscriptRepository`` — one canned ``Transcript`` per session id,
    the whole file. ``since`` is a stringified turn-count offset — a slice from there onward,
    the same forward-cursor shape the real one gives."""

    def __init__(self, by_session_id: dict[str, Transcript] | None = None) -> None:
        self._by_session_id = by_session_id or {}

    def read_turns(self, session_id: str, *, spawn_cwd: str | None, since: str | None = None) -> Transcript:
        if session_id not in self._by_session_id:
            return Transcript(session_id=session_id, available=False, reason="not_found", turns=[], truncated=False)
        full = self._by_session_id[session_id]
        offset = int(since) if since is not None else 0
        return replace(full, turns=full.turns[offset:])


class RaisingArchivedTranscriptRepository:
    """Stands in for the hub — any call fails the test immediately."""

    def read_turns(self, *, chunk_id: str, node_id: str, epoch: int) -> ArchivedTranscript:
        raise AssertionError("the runner-plane segment routes must never call the hub")


class _UnavailableOwnerResolver:
    """An :class:`ITranscriptRepositoryResolver` whose every recorded owner is unavailable."""

    def transcript_repository(self, harness_id: str) -> FakeTranscriptRepository:
        raise UnavailableHarnessError(harness_id, "transcripts")


def _app_with_segments(
    tmp_path: Path,
    *,
    repo: FakeTranscriptRepository | None = None,
    resolver: StaticTranscriptRepositoryResolver | _UnavailableOwnerResolver | None = None,
):
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    service = TranscriptService(
        leases=store,
        transcript_ledger=store,
        environments=store,
        transcripts=resolver or StaticTranscriptRepositoryResolver(repo or FakeTranscriptRepository()),
        archived=RaisingArchivedTranscriptRepository(),
        workspaces=single_workspace(FakeProvider({})),
    )
    return create_runner_app(
        config,
        store=store,
        services={TranscriptService: service},
    ), store


def _mint(
    store: SqlAlchemyRunnerStore,
    *,
    chunk: str = "ch_1",
    node: str = "nd_build",
    epoch: int = 1,
    lease: str = "lease_1",
    runner_id: str = "r1",
):
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease,
                chunk_id=chunk,
                graph_id="gr_1",
                node_id=node,
                node_name="build",
                epoch=epoch,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )


def test_index_returns_the_chunks_segments(tmp_path: Path) -> None:
    app, store = _app_with_segments(tmp_path)
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )

    resp = runner_client(app).get("/api/chunks/ch_1/transcripts")

    assert resp.status_code == 200
    body = resp.json()
    assert body["chunk_id"] == "ch_1"
    [entry] = body["segments"]
    assert (entry["node_id"], entry["epoch"], entry["spawn_generation"]) == ("nd_build", 1, 1)
    assert entry["harness_id"] == "claude_code"
    assert (entry["turn_range_start"], entry["turn_range_end"]) == (0, 0)
    assert entry["final"] is False
    assert_all_timestamps_utc(body)


def test_index_is_empty_for_a_chunk_this_runner_never_held(tmp_path: Path) -> None:
    app, store = _app_with_segments(tmp_path)
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )

    resp = runner_client(app).get("/api/chunks/ch_other/transcripts")

    assert resp.status_code == 200
    assert resp.json() == {"chunk_id": "ch_other", "segments": []}


def test_index_includes_every_segment_under_the_chunk_regardless_of_which_runner_id_its_lease_names(
    tmp_path: Path,
) -> None:
    """Ownership-exclusion: a chunk whose leases carry two DIFFERENT ``runner_id``s —
    unreachable in real fleet data, constructed only to prove the point — still reads back
    every segment this store holds; confinement is the physical store, never a filter on ``runner_id``."""
    app, store = _app_with_segments(tmp_path)
    _mint(store, lease="lease_1", node="nd_build", epoch=1, runner_id="r1")
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    _mint(store, lease="lease_2", node="nd_verify", epoch=1, runner_id="r2")
    record_spawn_in_unit(
        store,
        "lease_2",
        pid=2,
        process_start_time="2",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-b"),
        spawned_at=_NOW,
    )

    resp = runner_client(app).get("/api/chunks/ch_1/transcripts")

    assert resp.status_code == 200
    node_ids = {entry["node_id"] for entry in resp.json()["segments"]}
    assert node_ids == {"nd_build", "nd_verify"}


def test_content_returns_turns_for_a_known_segment(tmp_path: Path) -> None:
    turn = Turn(
        index=0,
        kind="env",
        timestamp=_NOW,
        text="hello",
        tool=None,
        thinking_redacted=False,
        sidechain=None,
        truncated=False,
    )
    repo = FakeTranscriptRepository(
        {"sess-a": Transcript(session_id="sess-a", available=True, reason=None, turns=[turn], truncated=False)}
    )
    app, store = _app_with_segments(tmp_path, repo=repo)
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")

    resp = runner_client(app).get(f"/api/chunks/ch_1/transcripts/{segment.segment_id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["segment_id"] == segment.segment_id
    assert body["truncated"] is False
    [turn_body] = body["turns"]
    assert turn_body["text"] == "hello"


def test_content_windows_a_same_session_resume_to_each_segments_own_turns(tmp_path: Path) -> None:
    """A resume reuses one session_id across two segments (``record_spawn``'s own cursor
    carry-forward) — each ``GET .../transcripts/{segment_id}`` must return its own slice of
    the shared file, never both coming back byte-identical."""

    def _turn(text: str) -> Turn:
        return Turn(
            index=0,
            kind="env",
            timestamp=_NOW,
            text=text,
            tool=None,
            thinking_redacted=False,
            sidechain=None,
            truncated=False,
        )

    whole_file = [_turn(f"turn{i}") for i in range(4)]
    repo = FakeTranscriptRepository(
        {"sess-a": Transcript(session_id="sess-a", available=True, reason=None, turns=whole_file, truncated=False)}
    )
    app, store = _app_with_segments(tmp_path, repo=repo)
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [gen1] = store.transcript_segments_for_chunk("ch_1")
    store.record_transcript_deltas(
        segment_id=gen1.segment_id,
        chunk_id="ch_1",
        cursor="2",
        shipped_bytes=10,
        shipped_turns=2,
        normalizer_version="v1",
        harness_version=None,
        payloads=["{}"],
        created_at=_NOW,
    )
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=2,
        process_start_time="2",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW + timedelta(minutes=1),
    )
    [gen2] = store.open_transcript_segments()
    # gen2 ships further turns after gen1 is already finalized — gen1's own bound must stay
    # its own frozen cursor, never gen2's still-advancing one.
    store.record_transcript_deltas(
        segment_id=gen2.segment_id,
        chunk_id="ch_1",
        cursor="4",
        shipped_bytes=20,
        shipped_turns=4,
        normalizer_version="v1",
        harness_version=None,
        payloads=["{}", "{}"],
        created_at=_NOW,
    )

    client = runner_client(app)
    gen1_body = client.get(f"/api/chunks/ch_1/transcripts/{gen1.segment_id}").json()
    gen2_body = client.get(f"/api/chunks/ch_1/transcripts/{gen2.segment_id}").json()

    assert [t["text"] for t in gen1_body["turns"]] == ["turn0", "turn1"]
    assert [t["text"] for t in gen2_body["turns"]] == ["turn2", "turn3"]


def test_content_reports_unavailability_rather_than_404_when_the_session_file_is_gone(tmp_path: Path) -> None:
    app, store = _app_with_segments(tmp_path)  # no fake entry for "sess-a" -> not_found
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")

    resp = runner_client(app).get(f"/api/chunks/ch_1/transcripts/{segment.segment_id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["truncated"] is True
    assert body["turns"] == []


def test_content_404s_for_an_unknown_segment_id(tmp_path: Path) -> None:
    app, _store = _app_with_segments(tmp_path)

    resp = runner_client(app).get("/api/chunks/ch_1/transcripts/seg_nope")

    assert resp.status_code == 404
    assert resp.headers["content-type"] == "application/problem+json"
    assert (resp.json()["type"], resp.json()["detail"]) == (TRANSCRIPT_SEGMENT_NOT_FOUND, "unknown segment seg_nope")


def test_content_is_503_transcript_owner_unavailable_when_the_recorded_owner_is_unavailable(tmp_path: Path) -> None:
    app, store = _app_with_segments(tmp_path, resolver=_UnavailableOwnerResolver())
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")

    resp = runner_client(app).get(f"/api/chunks/ch_1/transcripts/{segment.segment_id}")

    assert resp.status_code == 503
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["type"] == TRANSCRIPT_OWNER_UNAVAILABLE
    assert resp.json()["detail"] == f"coding harness {CLAUDE_CODE_HARNESS_ID!r} is unavailable for transcripts"


def test_content_404s_when_the_segment_belongs_to_a_different_chunk_in_the_url(tmp_path: Path) -> None:
    app, store = _app_with_segments(tmp_path)
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")

    resp = runner_client(app).get(f"/api/chunks/ch_other/transcripts/{segment.segment_id}")

    assert resp.status_code == 404


def test_a_segment_that_stopped_shipping_reads_truncated_in_the_index_and_its_content(tmp_path: Path) -> None:
    """A shipping stop loses content just as a marked truncation does: the index entry, the
    segment's content view, and its final record all share one ``truncated``."""
    turn = Turn(
        index=0,
        kind="env",
        timestamp=_NOW,
        text="hello",
        tool=None,
        thinking_redacted=False,
        sidechain=None,
        truncated=False,
    )
    repo = FakeTranscriptRepository(
        {"sess-a": Transcript(session_id="sess-a", available=True, reason=None, turns=[turn], truncated=False)}
    )
    app, store = _app_with_segments(tmp_path, repo=repo)
    _mint(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")
    store.stop_transcript_segment_shipping(segment.segment_id, reason="chunk_budget_exceeded")
    client = runner_client(app)

    [entry] = client.get("/api/chunks/ch_1/transcripts").json()["segments"]
    content = client.get(f"/api/chunks/ch_1/transcripts/{segment.segment_id}").json()

    assert entry["truncated"] is True
    assert content["truncated"] is True
