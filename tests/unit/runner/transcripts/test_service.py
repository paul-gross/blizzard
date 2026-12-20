"""``src/winter_fleet/runner/transcripts/service.py`` — home selection for a lease's transcript.

Every branch of the home-selection resolution table, driven against a real store (for
``lease``/``active_lease``) with fake local and archived repositories standing in for the
filesystem and the hub — so this file's job is the *resolution*, never the transport or
the normalization, both pinned elsewhere."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict, Unpack

from tests.support.factory_fields import NewLeaseFields
from tests.support.runner_fakes import (
    FakeArchivedTranscriptRepository,
    FakeProvider,
    SqlAlchemyRunnerStore,
    StaticTranscriptRepositoryResolver,
    make_store,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from tests.support.spawn_records import record_closure_in_unit, record_spawn_in_unit
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.transcripts.archived_repository import ArchivedTranscript
from winter_fleet.runner.transcripts.repository import Transcript, Turn
from winter_fleet.runner.transcripts.service import TranscriptService

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)
_KEY = ("ch_1", "nd_build", 1)


class FakeTranscriptRepository:
    """An in-process ``IReadTranscriptRepository`` — one canned ``Transcript`` per session id,
    the whole file. ``since`` is a stringified turn-count offset into that session's own
    list — a slice from there onward."""

    def __init__(self, by_session_id: dict[str, Transcript] | None = None) -> None:
        self._by_session_id = by_session_id or {}
        self.calls: list[tuple[str, str | None]] = []
        self.cwds: list[str | None] = []

    def read_turns(self, session_id: str, *, spawn_cwd: str | None, since: str | None = None) -> Transcript:
        self.calls.append((session_id, since))
        self.cwds.append(spawn_cwd)
        if session_id not in self._by_session_id:
            return Transcript(session_id=session_id, available=False, reason="not_found", turns=[], truncated=False)
        full = self._by_session_id[session_id]
        offset = int(since) if since is not None else 0
        return replace(full, turns=full.turns[offset:])


def _service(
    store: SqlAlchemyRunnerStore,
    *,
    local: FakeTranscriptRepository | None = None,
    archived: FakeArchivedTranscriptRepository | None = None,
):
    return TranscriptService(
        leases=store,
        transcript_ledger=store,
        environments=store,
        transcripts=StaticTranscriptRepositoryResolver(local or FakeTranscriptRepository()),
        archived=archived or FakeArchivedTranscriptRepository(),
        workspaces=single_workspace(FakeProvider({})),
    )


def _seed_lease(store: SqlAlchemyRunnerStore, **overrides: Unpack[NewLeaseFields]) -> None:
    fields: NewLeaseFields = {
        "lease_id": "lease_1",
        "chunk_id": "ch_1",
        "graph_id": "gr_1",
        "node_id": "nd_build",
        "node_name": "build",
        "epoch": 1,
        "retries_max": 2,
        "created_at": _NOW,
    }
    fields.update(overrides)
    store.record_mint(new_mint(NewLease(**fields)))


def _local_turn(text: str) -> Turn:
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


def _hub_turn(text: str) -> Turn:
    return Turn(
        index=0,
        kind="asst",
        timestamp=_NOW,
        text=text,
        tool=None,
        thinking_redacted=False,
        sidechain=None,
        truncated=False,
    )


def test_no_lease_ever_existed_resolves_to_none(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    assert _service(store).for_lease("no-such-lease") is None


def test_a_lease_with_no_session_yet_is_spawning_local_and_never_asks_the_hub(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)  # no record_spawn — session_id stays unset
    archived = FakeArchivedTranscriptRepository()

    resolved = _service(store, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.transcript.available is False
    assert resolved.transcript.reason == "spawning"
    assert resolved.provenance == "local"
    assert resolved.hub_unreachable is False
    assert archived.calls == []


def test_an_open_lease_reads_local_and_is_never_asked_of_the_hub(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a", available=True, reason=None, turns=[_local_turn("hi")], truncated=False
            )
        }
    )
    archived = FakeArchivedTranscriptRepository(
        {_KEY: ArchivedTranscript(status="found", turns=[_hub_turn("should never be seen")], truncated=False)}
    )

    resolved = _service(store, local=local, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "local"
    assert [t.text for t in resolved.transcript.turns] == ["hi"]
    assert resolved.hub_unreachable is False
    assert archived.calls == []  # An open lease is never asked of the hub at all


class _ClosureFields(TypedDict, total=False):
    lease_id: str
    chunk_id: str
    node_id: str
    reason: str
    closed_at: datetime


def _close(store: SqlAlchemyRunnerStore, **overrides: Unpack[_ClosureFields]) -> None:
    fields: _ClosureFields = {
        "lease_id": "lease_1",
        "chunk_id": "ch_1",
        "node_id": "nd_build",
        "reason": "transitioned",
        "closed_at": _NOW,
    }
    fields.update(overrides)
    record_closure_in_unit(store, **fields)


def _closed_lease(store: SqlAlchemyRunnerStore, *, unshipped_turn: bool = False) -> None:
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    if unshipped_turn:
        _buffer_unshipped_turn(store)  # buffered while open: a finalized segment takes no content
    _close(store)
    assert store.active_lease("lease_1") is None


def _buffer_unshipped_turn(store: SqlAlchemyRunnerStore) -> None:
    """One content row left unacked in the transcript lane's outbound buffer — what a
    closed lease looks like while the bounded drain is still catching up."""
    [segment] = store.open_transcript_segments()
    store.record_transcript_deltas(
        segment_id=segment.segment_id,
        chunk_id="ch_1",
        cursor="1",
        shipped_bytes=10,
        shipped_turns=1,
        normalizer_version="v1",
        harness_version="claude-code-1.0",
        payloads=['{"segment_id": "sg", "turns": []}'],
        created_at=_NOW,
    )


def test_a_closed_fully_acked_lease_serves_the_hubs_segments(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store)
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a",
                available=True,
                reason=None,
                turns=[_local_turn("should never be seen")],
                truncated=False,
            )
        }
    )
    archived = FakeArchivedTranscriptRepository(
        {_KEY: ArchivedTranscript(status="found", turns=[_hub_turn("from the hub")], truncated=False)}
    )

    resolved = _service(store, local=local, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "archived"
    assert resolved.transcript.available is True
    assert [t.text for t in resolved.transcript.turns] == ["from the hub"]
    assert resolved.hub_unreachable is False
    assert local.calls == []  # local is never consulted once the hub answers


def test_a_closed_lease_with_unshipped_turns_still_reads_local_not_the_hubs_prefix(tmp_path: Path) -> None:
    """*Local until acked, hub after*. A bounded drain leaves a just-closed
    lease's tail buffered, so the hub holds a **prefix**; serving that under the archived
    badge would silently shorten the transcript."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store, unshipped_turn=True)
    assert store.has_unshipped_transcript_content("ch_1") is True
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a",
                available=True,
                reason=None,
                turns=[_local_turn("the whole file"), _local_turn("including the tail")],
                truncated=False,
            )
        }
    )
    archived = FakeArchivedTranscriptRepository(
        {_KEY: ArchivedTranscript(status="found", turns=[_hub_turn("only the prefix")], truncated=False)}
    )

    resolved = _service(store, local=local, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "local"
    assert [t.text for t in resolved.transcript.turns] == ["the whole file", "including the tail"]
    assert archived.calls == []  # not even asked: the answer cannot be the hub's


def test_a_pending_final_marker_alone_does_not_hold_a_lease_local(tmp_path: Path) -> None:
    """A closed lease always leaves its segment's final marker unacked for a tick or two,
    and that marker carries no turns — treating it as unshipped content would strand every
    lease on the local file and make the hub read unreachable in practice."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store)
    assert [d.final for d in store.pending_transcript_outbound()] == [True]  # the marker, and only it

    archived = FakeArchivedTranscriptRepository(
        {_KEY: ArchivedTranscript(status="found", turns=[_hub_turn("from the hub")], truncated=False)}
    )

    resolved = _service(store, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "archived"
    assert [t.text for t in resolved.transcript.turns] == ["from the hub"]


def test_a_closed_lease_with_no_hub_segments_falls_back_to_local(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store)
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a", available=True, reason=None, turns=[_local_turn("from local")], truncated=False
            )
        }
    )
    archived = FakeArchivedTranscriptRepository()  # unscripted key -> "empty"

    resolved = _service(store, local=local, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "local"
    assert [t.text for t in resolved.transcript.turns] == ["from local"]
    assert resolved.hub_unreachable is False


def test_a_closed_lease_the_hub_holds_only_cap_rejected_records_falls_back_to_local(tmp_path: Path) -> None:
    """The hub answered, but holds nothing renderable — that empty "found" must not win
    unconditionally over an available local transcript."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store)
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a", available=True, reason=None, turns=[_local_turn("from local")], truncated=False
            )
        }
    )
    archived = FakeArchivedTranscriptRepository({_KEY: ArchivedTranscript(status="found", turns=[], truncated=True)})

    resolved = _service(store, local=local, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "local"
    assert [t.text for t in resolved.transcript.turns] == ["from local"]
    assert resolved.hub_unreachable is False


def test_a_closed_lease_the_hub_refuses_falls_back_to_local(tmp_path: Path) -> None:
    """A refusal is a definite answer, not a transport failure — resolved to local
    exactly like "holds nothing", never the hub-unreachable state."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store)
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a", available=True, reason=None, turns=[_local_turn("from local")], truncated=False
            )
        }
    )
    archived = FakeArchivedTranscriptRepository({_KEY: ArchivedTranscript(status="refused", turns=[], truncated=False)})

    resolved = _service(store, local=local, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "local"
    assert resolved.hub_unreachable is False


def test_a_closed_lease_the_hub_is_unreachable_but_local_still_answers_falls_back_quietly(tmp_path: Path) -> None:
    """One non-obvious cell: the hub is unreachable, but local can still answer, so
    the wire's ``hub_unreachable`` flag stays unset — the closed-lease view degrades to
    local without flagging an outage the operator has no local evidence of."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store)
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a", available=True, reason=None, turns=[_local_turn("from local")], truncated=False
            )
        }
    )
    archived = FakeArchivedTranscriptRepository(
        {_KEY: ArchivedTranscript(status="unreachable", turns=[], truncated=False)}
    )

    resolved = _service(store, local=local, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "local"
    assert [t.text for t in resolved.transcript.turns] == ["from local"]
    assert resolved.hub_unreachable is False


def test_a_closed_lease_the_hub_is_unreachable_and_local_cannot_answer_either_flags_it(tmp_path: Path) -> None:
    """The remaining cell: the hub is unreachable *and* local cannot answer either — the
    only case the wire's ``hub_unreachable`` flag is set."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _closed_lease(store)  # no local fake entry for "sess-a" -> not_found
    archived = FakeArchivedTranscriptRepository(
        {_KEY: ArchivedTranscript(status="unreachable", turns=[], truncated=False)}
    )

    resolved = _service(store, archived=archived).for_lease("lease_1")

    assert resolved is not None
    assert resolved.provenance == "local"
    assert resolved.transcript.available is False
    assert resolved.transcript.reason == "not_found"
    assert resolved.hub_unreachable is True


# --- runner-plane chunk-scoped segment reads -----------------------


def test_segments_for_chunk_returns_the_chunks_own_ledger_rows(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )

    segments = _service(store).segments_for_chunk("ch_1")

    assert [s.chunk_id for s in segments] == ["ch_1"]
    assert segments[0].session_id == "sess-a"


def test_segments_for_chunk_is_empty_for_a_chunk_this_store_never_held(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )

    assert _service(store).segments_for_chunk("ch_other") == []


def test_segment_content_is_none_for_an_unknown_segment_id(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    assert _service(store).segment_content("ch_1", "seg_nope") is None


def test_segment_content_is_none_when_the_segment_belongs_to_a_different_chunk(tmp_path: Path) -> None:
    """The route's ownership check — a segment fetched under the wrong ``chunk_id`` in the
    URL resolves as though it never existed, same as an unknown id."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")

    assert _service(store).segment_content("ch_other", segment.segment_id) is None


def test_segment_content_reads_the_session_file_local_only_never_the_hub(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")
    local = FakeTranscriptRepository(
        {
            "sess-a": Transcript(
                session_id="sess-a", available=True, reason=None, turns=[_local_turn("hi")], truncated=False
            )
        }
    )
    archived = FakeArchivedTranscriptRepository(
        {_KEY: ArchivedTranscript(status="found", turns=[_hub_turn("should never be seen")], truncated=False)}
    )

    content = _service(store, local=local, archived=archived).segment_content("ch_1", segment.segment_id)

    assert content is not None
    assert content.available is True
    assert content.final is False
    assert content.truncated is False
    assert [t.text for t in content.turns] == ["hi"]
    assert archived.calls == []


def _spawned_segment_content(store: SqlAlchemyRunnerStore, spawn_cwd: str | None) -> FakeTranscriptRepository:
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
        spawn_cwd=spawn_cwd,
    )
    store.record_binding(chunk_id="ch_1", environment_id="env-1", workdir="/ws/bound", bound_at=_NOW, workspace_id=None)
    [segment] = store.transcript_segments_for_chunk("ch_1")
    local = FakeTranscriptRepository()
    _service(store, local=local).segment_content("ch_1", segment.segment_id)
    return local


def test_segment_content_reads_the_segments_frozen_spawn_cwd(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")

    local = _spawned_segment_content(store, "/frozen")

    assert local.cwds == ["/frozen"]


def test_segment_content_derives_the_spawn_cwd_when_the_segment_froze_none(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")

    local = _spawned_segment_content(store, None)

    assert len(local.cwds) == 1 and local.cwds[0] is not None and local.cwds[0].endswith("/ws/bound")


def test_segment_content_windows_a_same_session_resume_to_each_segments_own_turns(tmp_path: Path) -> None:
    """A resume reuses one session_id across two segments (``record_spawn``'s own cursor
    carry-forward) — each segment's own content must be its own slice of the shared file,
    never the whole file both would otherwise return byte-identical."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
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
        pid=101,
        process_start_time="start-101",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW + timedelta(minutes=1),
    )
    [gen2] = store.open_transcript_segments()
    assert gen2.cursor == "2"  # carried forward from gen1's own cursor

    whole_file = [_local_turn(f"turn{i}") for i in range(4)]
    local = FakeTranscriptRepository(
        {"sess-a": Transcript(session_id="sess-a", available=True, reason=None, turns=whole_file, truncated=False)}
    )
    service = _service(store, local=local)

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

    gen1_content = service.segment_content("ch_1", gen1.segment_id)
    gen2_content = service.segment_content("ch_1", gen2.segment_id)

    assert gen1_content is not None
    assert [t.text for t in gen1_content.turns] == ["turn0", "turn1"]
    assert gen2_content is not None
    assert [t.text for t in gen2_content.turns] == ["turn2", "turn3"]


def test_segment_content_reports_unavailability_rather_than_raising_when_the_file_is_gone(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store)
    record_spawn_in_unit(
        store,
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    [segment] = store.transcript_segments_for_chunk("ch_1")

    content = _service(store).segment_content("ch_1", segment.segment_id)  # no fake entry -> not_found

    assert content is not None
    assert content.available is False
    assert content.truncated is True
    assert content.turns == []
