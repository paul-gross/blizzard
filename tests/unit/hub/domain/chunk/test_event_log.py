"""The operational event log, unit tier: store writes/reads, feed derivation, migration (#125).

``event_log`` is an append-only operational-fact table (``bzh:facts-not-status``): one
row per thing that happened, no status column. These tests pin round-trip, filtering,
supersession, feed ordering, and the migration."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, insert

from tests.support.chunk_stores import ChunkStores
from tests.support.migrations.event_log import T0
from tests.support.scaffolding import (
    chunk_stores,
    chunk_unit,
    hub_store_connections,
    migrate_to,
    seed_chunk,
    seed_graph,
    seed_lease,
    stamp,
)
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.hub.domain.chunk.live_reads import OpenEscalationReads
from winter_fleet.hub.domain.chunk.model import (
    EscalationOpen,
    EventFeed,
    EventPosition,
    OperationalEvent,
    decide_close_enqueue,
)
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.kernel.pagination import MalformedCursor, encode_cursor
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_escalations_store import ChunkEscalationsStore


def _open_escalations(store: ChunkStores) -> OpenEscalationReads:
    return OpenEscalationReads(escalations=store.escalations, facts=store.facts)


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _store(tmp_path: Path) -> tuple[ChunkStores, Engine, FixedClock]:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=T0)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=T0)
        seed_chunk(conn, "ch_b", graph_id="gr_1", at=T0)
    clock = FixedClock(T0)
    return chunk_stores(engine, clock), engine, clock


def test_record_event_roundtrips_columns_and_json_detail(tmp_path: Path) -> None:
    store, _, _clock = _store(tmp_path)
    store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="runner-1",
        chunk_id="ch_a",
        lease_id="lease-1",
        node_name="build",
        message="worker exited without a session-end",
        detail={"via": "advance", "reason": "failed", "stderr_tail": "boom"},
        at=_at(10),
    )
    (row,) = store.events.list_events()
    assert row.severity == "critical"
    assert row.kind == "worker-lost"
    assert row.runner_id == "runner-1"
    assert row.chunk_id == "ch_a"
    assert row.lease_id == "lease-1"
    assert row.node_name == "build"
    assert row.message == "worker exited without a session-end"
    assert row.detail == {"via": "advance", "reason": "failed", "stderr_tail": "boom"}
    assert row.recorded_at == _at(10)
    assert row.id > 0


def test_runner_scoped_event_carries_no_chunk(tmp_path: Path) -> None:
    store, _, _clock = _store(tmp_path)
    store.events.record_event(
        severity=EventLogSeverity.WARNING,
        kind="command-failed",
        runner_id="runner-1",
        chunk_id=None,
        lease_id=None,
        node_name=None,
        message="git push failed",
        detail=None,
        at=_at(5),
    )
    (row,) = store.events.list_events()
    assert row.chunk_id is None
    assert row.lease_id is None
    assert row.detail is None


def test_list_events_filters_and_orders_newest_first_bounded(tmp_path: Path) -> None:
    store, _, _clock = _store(tmp_path)
    store.events.record_event(
        severity=EventLogSeverity.INFO,
        kind="attempt-abandoned",
        runner_id="r1",
        chunk_id="ch_a",
        lease_id=None,
        node_name=None,
        message="a",
        detail=None,
        at=_at(1),
    )
    store.events.record_event(
        severity=EventLogSeverity.WARNING,
        kind="attempt-failed",
        runner_id="r1",
        chunk_id="ch_a",
        lease_id=None,
        node_name=None,
        message="b",
        detail=None,
        at=_at(2),
    )
    store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="r2",
        chunk_id="ch_b",
        lease_id=None,
        node_name=None,
        message="c",
        detail=None,
        at=_at(3),
    )

    # Newest-first over recorded_at.
    assert [e.message for e in store.events.list_events()] == ["c", "b", "a"]
    # Filters.
    assert [e.message for e in store.events.list_events(severity=EventLogSeverity.WARNING)] == ["b"]
    assert [e.message for e in store.events.list_events(runner_id="r2")] == ["c"]
    assert [e.message for e in store.events.list_events(chunk_id="ch_a")] == ["b", "a"]
    assert [e.message for e in store.events.list_events(since=_at(2))] == ["c", "b"]
    # Bounded.
    assert [e.message for e in store.events.list_events(limit=1)] == ["c"]


def test_list_events_cap_keeps_the_newest_rows_regardless_of_severity(tmp_path: Path) -> None:
    store, _, _clock = _store(tmp_path)
    store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="r1",
        chunk_id="ch_a",
        lease_id=None,
        node_name=None,
        message="old-critical",
        detail=None,
        at=_at(1),
    )
    for sec in (2, 3, 4, 5):
        store.events.record_event(
            severity=EventLogSeverity.WARNING if sec % 2 else EventLogSeverity.INFO,
            kind="attempt-failed",
            runner_id="r1",
            chunk_id="ch_a",
            lease_id=None,
            node_name=None,
            message=f"row-{sec}",
            detail=None,
            at=_at(sec),
        )

    # A limit=3 read over 5 rows drops the old critical for the newer warning/info rows.
    assert [e.message for e in store.events.list_events(limit=3)] == ["row-5", "row-4", "row-3"]
    assert [e.message for e in store.events.list_events()][-1] == "old-critical"


def test_list_open_escalations_applies_supersession_fleet_wide(tmp_path: Path) -> None:
    store, engine, clock = _store(tmp_path)
    with engine.begin() as conn:  # seed the requeue and stop cases' chunks
        seed_chunk(conn, "ch_c", graph_id="gr_1", at=T0)
        seed_chunk(conn, "ch_d", graph_id="gr_1", at=T0)
        seed_chunk(conn, "ch_e", graph_id="gr_1", at=T0)
        seed_chunk(conn, "ch_f", graph_id="gr_1", at=T0)

    # ch_a: escalation, nothing after it -> OPEN.
    with chunk_unit(hub_store_connections(engine), "ch_a") as unit:
        store.escalations.record_escalation(
            "ch_a",
            epoch=1,
            takeover_command="cd a && resume",
            at=_at(10),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    # ch_b: escalation then a LATER lease mint -> superseded (closed).
    with chunk_unit(hub_store_connections(engine), "ch_b") as unit:
        store.escalations.record_escalation(
            "ch_b",
            epoch=1,
            takeover_command="cd b && resume",
            at=_at(10),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    seed_lease(engine, "ch_b", epoch=2, runner_id="r1", at=_at(20))
    # ch_c: escalation then a LATER requeue -> superseded (closed).
    with chunk_unit(hub_store_connections(engine), "ch_c") as unit:
        store.escalations.record_escalation(
            "ch_c",
            epoch=1,
            takeover_command="cd c && resume",
            at=_at(10),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    with chunk_unit(hub_store_connections(engine), "ch_c") as unit:
        store.movement.record_requeue(
            "ch_c",
            at=_at(20),
            transaction=unit,
        )
    # ch_d: escalation then a LATER stop -> superseded (#292). This read feeds the critical
    # `needs-human` row in `GET /api/events`, so a stopped chunk must leave it.
    with chunk_unit(hub_store_connections(engine), "ch_d") as unit:
        store.escalations.record_escalation(
            "ch_d",
            epoch=1,
            takeover_command="cd d && resume",
            at=_at(10),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    clock.instant = _at(20)
    with chunk_unit(hub_store_connections(engine), "ch_d") as unit:
        store.lifecycle.record_stop("ch_d", by="operator", at=_at(20), waiting=(), transaction=unit)
    # ch_e: stop then a LATER escalation -> still dropped; a stopped chunk is terminal, so the
    # store query excludes it before the escalation's ordering is ever consulted.
    clock.instant = _at(10)
    with chunk_unit(hub_store_connections(engine), "ch_e") as unit:
        store.lifecycle.record_stop("ch_e", by="operator", at=_at(10), waiting=(), transaction=unit)
    # Seeded as a raw row: the write fence refuses an escalation on a stopped chunk, so the
    # store cannot produce this ordering — only the read's exclusion can be pinned.
    with engine.begin() as conn:
        conn.execute(
            insert(s.escalations).values(
                stamp(
                    s.escalations,
                    chunk_id="ch_e",
                    epoch=1,
                    takeover_command="cd e && resume",
                    wrapped_takeover_command="",
                    recorded_at=_at(20),
                )
            )
        )
    # ch_f: escalation then the chunk REACHES DONE elsewhere -> superseded (#293). No later
    # lease is minted here, so completion is the only arm that can close it.
    with chunk_unit(hub_store_connections(engine), "ch_f") as unit:
        store.escalations.record_escalation(
            "ch_f",
            epoch=1,
            takeover_command="cd f && resume",
            at=_at(10),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    with chunk_unit(hub_store_connections(engine), "ch_f") as unit:
        store.movement.record_transition(
            transition_id="tr_f1",
            chunk_id="ch_f",
            from_node_id=None,
            to_node_id=RESERVED_TERMINAL,
            choice_name="pass",
            epoch=1,
            runner_id="r1",
            at=_at(20),
            artifacts=[],
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            close_decision=decide_close_enqueue([], lambda _: True),
            transaction=unit,
            starts_next=False,
        )

    # ch_f drops because it DERIVES done, not incidentally — pin the mechanism, not the count.
    ch_f_facts = store.facts.load_facts("ch_f")
    assert ch_f_facts is not None and ch_f_facts.status() is ChunkStatus.DONE

    opens = _open_escalations(store).list_open_escalations()
    assert sorted(e.chunk_id for e in opens) == ["ch_a"]
    assert next(e.takeover_command for e in opens if e.chunk_id == "ch_a") == "cd a && resume"


def test_event_feed_sorts_by_recency_across_severities() -> None:
    events = [
        OperationalEvent(
            id=1,
            recorded_at=_at(1),
            severity=EventLogSeverity.INFO,
            kind="k",
            runner_id="r",
            chunk_id=None,
            lease_id=None,
            node_name=None,
            message="info-old",
            detail=None,
        ),
        OperationalEvent(
            id=2,
            recorded_at=_at(9),
            severity=EventLogSeverity.WARNING,
            kind="k",
            runner_id="r",
            chunk_id=None,
            lease_id=None,
            node_name=None,
            message="warn-new",
            detail=None,
        ),
        OperationalEvent(
            id=3,
            recorded_at=_at(2),
            severity=EventLogSeverity.CRITICAL,
            kind="k",
            runner_id="r",
            chunk_id=None,
            lease_id=None,
            node_name=None,
            message="crit-old",
            detail=None,
        ),
    ]
    escalations = [EscalationOpen(escalation_id=4, chunk_id="ch_z", recorded_at=_at(8), takeover_command="cd z")]
    feed = EventFeed.of(events, escalations).rows
    # Newest first whatever the severity: warn-new t9, projected needs-human t8, crit-old t2, info-old t1.
    assert [e.message if e.kind == "k" else e.kind for e in feed] == ["warn-new", "needs-human", "crit-old", "info-old"]
    assert [e.severity for e in feed] == ["warning", "critical", "critical", "info"]
    # The projected escalation carries a negative synthetic id.
    projected = next(e for e in feed if e.kind == "needs-human")
    assert projected.id == -4
    # It names its chunk and, naming no runner, carries `runner_id=None` rather than `""`.
    assert projected.chunk_id == "ch_z"
    assert projected.runner_id is None


def test_event_feed_escalation_message_does_not_overclaim_resume() -> None:
    """The feed message points at the escalation without reproducing what it carries —
    neither a runner-composed resume command nor a hub-authored prose field may leak
    into the message; the two-branch wording keys only on whether the raw field is set."""
    runner_composed = EscalationOpen(
        escalation_id=1, chunk_id="ch_a", recorded_at=_at(1), takeover_command="cd /ws/e1 && claude --resume sess-a"
    )
    hub_authored_empty = EscalationOpen(escalation_id=2, chunk_id="ch_b", recorded_at=_at(2), takeover_command="")
    hub_authored_prose = EscalationOpen(
        escalation_id=3,
        chunk_id="ch_c",
        recorded_at=_at(3),
        takeover_command="cross-graph target `x` names no enabled graph — …",
    )

    feed = EventFeed.of([], [runner_composed, hub_authored_empty, hub_authored_prose]).rows
    by_chunk = {e.chunk_id: e.message for e in feed}

    assert by_chunk["ch_a"] == "chunk ch_a needs a human — see the chunk's escalation for how to proceed"
    assert by_chunk["ch_b"] == "chunk ch_b needs a human"
    # The prose shape rides the populated-field branch — same pointer wording, no
    # reproduction of the prose itself.
    assert by_chunk["ch_c"] == "chunk ch_c needs a human — see the chunk's escalation for how to proceed"
    # The regression class that matters: the raw field's content interpolated into
    # the message. These fire on any wording that embeds it.
    assert "claude --resume" not in by_chunk["ch_a"]
    assert "cross-graph" not in by_chunk["ch_c"]


def test_newest_escalation_per_chunk_breaks_a_recorded_at_tie_by_id(tmp_path: Path) -> None:
    store, engine, _clock = _store(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_tie", graph_id="gr_1", at=T0)
        for command in ("first", "second"):
            conn.execute(
                insert(s.escalations).values(
                    stamp(
                        s.escalations,
                        chunk_id="ch_tie",
                        epoch=1,
                        takeover_command=command,
                        recorded_at=_at(10),
                        cause=None,
                        detail=None,
                    )
                )
            )

    escalations = store.escalations
    assert isinstance(escalations, ChunkEscalationsStore)
    newest = escalations.newest_escalation_per_chunk()

    assert {chunk_id: row.takeover_command for chunk_id, row in newest.items()} == {"ch_tie": "second"}


def test_newest_escalation_per_chunk_picks_the_newest_recorded_at_per_chunk_and_skips_ephemeral_chunks(
    tmp_path: Path,
) -> None:
    store, engine, _clock = _store(tmp_path)

    def escalate(conn: Connection, chunk_id: str, command: str, *, at: datetime) -> None:
        conn.execute(
            insert(s.escalations).values(
                stamp(
                    s.escalations,
                    chunk_id=chunk_id,
                    epoch=1,
                    takeover_command=command,
                    recorded_at=at,
                    cause=None,
                    detail=None,
                )
            )
        )

    with engine.begin() as conn:
        seed_chunk(conn, "ch_deleted", graph_id="gr_1", at=T0)
        seed_chunk(conn, "ch_grouped", graph_id="gr_1", at=T0)
        # The newer recorded_at lands first, so it holds the lower id.
        escalate(conn, "ch_a", "newer", at=_at(20))
        escalate(conn, "ch_a", "older", at=_at(10))
        escalate(conn, "ch_b", "only", at=_at(5))
        escalate(conn, "ch_deleted", "deleted", at=_at(1))
        escalate(conn, "ch_grouped", "grouped", at=_at(1))
        conn.execute(
            insert(s.chunk_deleted).values(
                stamp(s.chunk_deleted, chunk_id="ch_deleted", deleted_at=_at(2), deleted_by="op")
            )
        )
        conn.execute(
            insert(s.chunk_grouped).values(
                stamp(s.chunk_grouped, chunk_id="ch_grouped", grouped_into="ch_b", grouped_at=_at(2))
            )
        )

    escalations = store.escalations
    assert isinstance(escalations, ChunkEscalationsStore)
    newest = escalations.newest_escalation_per_chunk()

    assert {chunk_id: row.takeover_command for chunk_id, row in newest.items()} == {"ch_a": "newer", "ch_b": "only"}


def _raw_event(engine: Engine, *, kind: str, severity: str, message: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(s.event_log).values(
                stamp(s.event_log, recorded_at=_at(10), severity=severity, kind=kind, message=message)
            )
        )


def _seed_unrecognized_severities(engine: Engine) -> None:
    _raw_event(engine, kind="attempt-failed", severity="info", message="recognized")
    _raw_event(engine, kind="attempt-abandoned", severity="bogus", message="kind-fallback")
    _raw_event(engine, kind="mystery-kind", severity="bogus", message="unknown-kind")


def test_list_events_narrows_an_unknown_severity_by_its_kind_and_an_unknown_kind_to_critical(tmp_path: Path) -> None:
    store, engine, _clock = _store(tmp_path)
    _seed_unrecognized_severities(engine)

    by_message = {e.message: e.severity for e in store.events.list_events()}

    assert by_message["recognized"] is EventLogSeverity.INFO
    assert by_message["kind-fallback"] is EventLogSeverity.INFO
    assert by_message["unknown-kind"] is EventLogSeverity.CRITICAL


def test_activity_events_since_narrows_an_unknown_severity_by_its_kind_and_an_unknown_kind_to_critical(
    tmp_path: Path,
) -> None:
    store, engine, _clock = _store(tmp_path)
    _seed_unrecognized_severities(engine)

    by_kind = {e.kind: e.severity for e in store.events.activity_events_since(T0, limit=10)}

    assert by_kind == {
        "attempt-failed": EventLogSeverity.INFO,
        "attempt-abandoned": EventLogSeverity.INFO,
        "mystery-kind": EventLogSeverity.CRITICAL,
    }
    assert all(type(severity) is EventLogSeverity for severity in by_kind.values())


def _record(store: ChunkStores, *, kind: str, message: str, at: datetime) -> None:
    store.events.record_event(
        severity=EventLogSeverity.WARNING,
        kind=kind,
        runner_id="r1",
        chunk_id=None,
        lease_id=None,
        node_name=None,
        message=message,
        detail=None,
        at=at,
    )


def test_list_events_keyset_pages_walk_every_row_once_including_instant_ties(tmp_path: Path) -> None:
    store, _, _clock = _store(tmp_path)
    for n in range(10):
        _record(store, kind="worker-lost" if n % 2 else "attempt-failed", message=f"m{n}", at=_at(n // 4))
    walked: list[OperationalEvent] = []
    before: EventPosition | None = None
    while True:
        page = store.events.list_events(before=before, limit=3)
        walked += page
        if len(page) < 3:
            break
        before = EventPosition(page[-1].recorded_at, page[-1].id)
    assert [e.message for e in walked] == [f"m{n}" for n in reversed(range(10))]
    assert len({e.id for e in walked}) == 10


def test_list_events_until_is_exclusive_and_kind_is_exact_and_both_compose_with_the_keyset(tmp_path: Path) -> None:
    store, _, _clock = _store(tmp_path)
    for n in range(8):
        _record(store, kind="worker-lost" if n % 2 else "attempt-failed", message=f"m{n}", at=_at(n))
    assert [e.message for e in store.events.list_events(until=_at(3))] == ["m2", "m1", "m0"]
    assert [e.message for e in store.events.list_events(kind="worker-lost")] == ["m7", "m5", "m3", "m1"]
    assert store.events.list_events(kind="worker-") == []
    newest = store.events.list_events(kind="worker-lost", limit=2)[-1]
    older = store.events.list_events(
        kind="worker-lost", until=_at(7), before=EventPosition(newest.recorded_at, newest.id), limit=5
    )
    assert [e.message for e in older] == ["m3", "m1"]


def test_event_position_cursor_round_trips_and_refuses_what_no_page_minted() -> None:
    position = EventPosition(_at(7), -3)
    assert EventPosition.decode(position.cursor()) == position
    for bad in (
        "",
        "x",
        "W10",
        encode_cursor("not-a-time", 1),
        encode_cursor(7, 1),
        encode_cursor("2026-01-01T00:00:00Z", "1"),
    ):
        with pytest.raises(MalformedCursor):
            EventPosition.decode(bad)


def test_event_feed_page_sets_a_cursor_only_when_a_further_row_exists() -> None:
    def row(id: int) -> OperationalEvent:
        return OperationalEvent(
            id=id,
            recorded_at=_at(id),
            severity=EventLogSeverity.INFO,
            kind="k",
            runner_id=None,
            chunk_id=None,
            lease_id=None,
            node_name=None,
            message="m",
            detail=None,
        )

    escalation = EscalationOpen(escalation_id=1, chunk_id="ch", recorded_at=_at(2), takeover_command="")
    full = EventFeed.page([row(3), row(1)], [escalation], limit=3)
    assert [e.id for e in full.rows] == [3, -1, 1]
    assert full.next_cursor is None
    cut = EventFeed.page([row(3), row(1)], [escalation], limit=2)
    assert [e.id for e in cut.rows] == [3, -1]
    assert cut.next_cursor is not None
    assert EventPosition.decode(cut.next_cursor) == EventPosition(_at(2), -1)
    assert not escalation.matches(before=EventPosition(_at(2), -1))
    assert escalation.matches(before=EventPosition(_at(2), 0))
