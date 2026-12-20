"""``GET /api/events`` — the operational event feed read.

Proves AC#2 and AC#5: the read returns ``event_log`` unified with every open escalation,
newest first, honouring the ``severity``/``runner_id``/``chunk_id``/
``since`` filters and the bounded default page — and a malformed ``since`` 422s.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import NoReturn

import pytest

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    chunk_stores,
    chunk_unit,
    count_queries,
    count_rows_read,
    hub_store_connections,
    seed_chunk,
    seed_graph,
    seed_lease,
)
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission


def _events(hub: HubHarness, **params: str | int) -> list[dict[str, object]]:
    resp = hub.client.get("/api/events", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["events"]


def test_events_feed_unifies_open_escalations_filtered_and_ordered(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        for cid in ("ch_a", "ch_b", "ch_c"):
            seed_chunk(conn, cid, graph_id="gr_1", at=t0)

    def at(sec: int):
        return t0 + timedelta(seconds=sec)

    # event_log rows across two runners and two chunks.
    store.events.record_event(
        severity=EventLogSeverity.INFO,
        kind="attempt-abandoned",
        runner_id="r1",
        chunk_id="ch_a",
        lease_id=None,
        node_name="build",
        message="abandoned",
        detail=None,
        at=at(1),
    )
    store.events.record_event(
        severity=EventLogSeverity.WARNING,
        kind="attempt-failed",
        runner_id="r1",
        chunk_id="ch_a",
        lease_id="l1",
        node_name="build",
        message="retried",
        detail={"via": "advance"},
        at=at(2),
    )
    store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="r2",
        chunk_id="ch_b",
        lease_id="l2",
        node_name="review",
        message="lost",
        detail=None,
        at=at(3),
    )
    # A hub-authored row — names no runner (blizzard-context:/domain/operations.md).
    store.events.record_event(
        severity=EventLogSeverity.INFO,
        kind="work-item-closed",
        runner_id=None,
        chunk_id="ch_b",
        lease_id=None,
        node_name=None,
        message="closed",
        detail=None,
        at=at(0),
    )

    # ch_c: an OPEN escalation (projects into the feed as needs-human/critical).
    with chunk_unit(hub_store_connections(hub.engine), "ch_c") as unit:
        store.escalations.record_escalation(
            "ch_c",
            epoch=1,
            takeover_command="cd c && resume",
            at=at(4),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause="retries-exhausted",
            detail="retries 2/2 used; last failure: verdict missing",
            transaction=unit,
        )
    # ch_a: an escalation SUPERSEDED by a later lease mint -> excluded from the feed.
    with chunk_unit(hub_store_connections(hub.engine), "ch_a") as unit:
        store.escalations.record_escalation(
            "ch_a",
            epoch=1,
            takeover_command="cd a && resume",
            at=at(1),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    seed_lease(hub.engine, "ch_a", epoch=2, runner_id="r1", at=at(5))

    feed = _events(hub)
    # Newest first whatever the severity, so the order below is purely by recency. The superseded
    # ch_a escalation is absent.
    assert [(e["severity"], e["kind"]) for e in feed] == [
        ("critical", "needs-human"),
        ("critical", "worker-lost"),
        ("warning", "attempt-failed"),
        ("info", "attempt-abandoned"),
        ("info", "work-item-closed"),
    ]
    # detail round-trips.
    assert next(e for e in feed if e["kind"] == "attempt-failed")["detail"] == {"via": "advance"}
    # The projected escalation names its chunk — and, naming no runner, serves
    # `runner_id: null` rather than `""`.
    projected = next(e for e in feed if e["kind"] == "needs-human")
    assert projected["chunk_id"] == "ch_c"
    assert projected["runner_id"] is None
    assert projected["detail"] == {
        "cause": "retries-exhausted",
        "detail": "retries 2/2 used; last failure: verdict missing",
    }
    # A real, hub-authored event_log row reads back the same way — a null runner, not
    # the retired `'hub'` sentinel — and a `runner_id=hub` filter matches nothing.
    hub_authored = next(e for e in feed if e["kind"] == "work-item-closed")
    assert hub_authored["runner_id"] is None
    assert _events(hub, runner_id="hub") == []
    # Every other real event_log row still names its reporting runner.
    assert all(e["runner_id"] for e in feed if e["kind"] not in ("needs-human", "work-item-closed"))

    # Filters.
    assert [e["kind"] for e in _events(hub, severity="critical")] == ["needs-human", "worker-lost"]
    assert [e["kind"] for e in _events(hub, runner_id="r1")] == ["attempt-failed", "attempt-abandoned"]
    assert [e["kind"] for e in _events(hub, chunk_id="ch_a")] == ["attempt-failed", "attempt-abandoned"]
    assert [e["kind"] for e in _events(hub, chunk_id="ch_c")] == ["needs-human"]
    assert {e["kind"] for e in _events(hub, since=iso_utc(at(3)))} == {"needs-human", "worker-lost"}
    # Bounded.
    assert len(_events(hub, limit=1)) == 1


def test_a_projected_escalation_keeps_its_id_when_another_escalation_closes(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        for cid in ("ch_a", "ch_b"):
            seed_chunk(conn, cid, graph_id="gr_1", at=t0)
    for sec, cid in enumerate(("ch_a", "ch_b"), start=1):
        with chunk_unit(hub_store_connections(hub.engine), cid) as unit:
            store.escalations.record_escalation(
                cid,
                epoch=1,
                takeover_command="",
                at=t0 + timedelta(seconds=sec),
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=False,
                cause=None,
                detail=None,
                transaction=unit,
            )

    def ids() -> dict[object, object]:
        return {e["chunk_id"]: e["id"] for e in _events(hub)}

    before = ids()
    assert set(before) == {"ch_a", "ch_b"}
    assert all(isinstance(i, int) and i < 0 for i in before.values())
    assert len(set(before.values())) == 2

    # ch_b's escalation is superseded by a later lease mint; ch_a's is the one left open.
    seed_lease(hub.engine, "ch_b", epoch=2, runner_id="r1", at=t0 + timedelta(seconds=5))
    assert ids() == {"ch_a": before["ch_a"]}


def test_events_feed_cap_keeps_the_newest_rows(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=t0)

    def at(sec: int):
        return t0 + timedelta(seconds=sec)

    store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="r1",
        chunk_id="ch_a",
        lease_id=None,
        node_name=None,
        message="old-critical",
        detail=None,
        at=at(1),
    )
    for sec in (2, 3, 4, 5):
        store.events.record_event(
            severity=EventLogSeverity.WARNING,
            kind="attempt-failed",
            runner_id="r1",
            chunk_id="ch_a",
            lease_id=None,
            node_name=None,
            message=f"warning-{sec}",
            detail=None,
            at=at(sec),
        )

    # End to end through the API: a limit=3 read over 5 rows keeps the three newest, dropping
    # the older critical, and the runner/chunk filters compose with the recency ordering.
    feed = _events(hub, limit=3)
    assert [e["message"] for e in feed] == ["warning-5", "warning-4", "warning-3"]
    assert [e["message"] for e in _events(hub, runner_id="r1")] == [
        "warning-5",
        "warning-4",
        "warning-3",
        "warning-2",
        "old-critical",
    ]


def test_a_filter_applies_before_the_limit_truncates(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=t0)

    store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="r1",
        chunk_id="ch_a",
        lease_id=None,
        node_name=None,
        message="old-critical",
        detail=None,
        at=t0 + timedelta(seconds=1),
    )
    for sec in (2, 3, 4, 5):
        store.events.record_event(
            severity=EventLogSeverity.WARNING,
            kind="attempt-failed",
            runner_id="r1",
            chunk_id="ch_a",
            lease_id=None,
            node_name=None,
            message=f"warning-{sec}",
            detail=None,
            at=t0 + timedelta(seconds=sec),
        )

    # The critical row is older than every warning, so capping the unfiltered rows to one
    # before filtering would keep only warning-5 and return nothing.
    feed = _events(hub, severity="critical", limit=1)
    assert [e["message"] for e in feed] == ["old-critical"]


def test_limit_above_the_cap_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.get("/api/events", params={"limit": 1000}).status_code == 200
    assert hub.client.get("/api/events", params={"limit": 1001}).status_code == 422


def test_malformed_since_422s(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get("/api/events", params={"since": "not-a-date"})
    assert resp.status_code == 422, resp.text


def test_naive_since_with_open_escalation_does_not_500(tmp_path: Path) -> None:
    # A well-formed but tz-NAIVE `since` (an ordinary date-picker input) must not 500
    # when the feed projects an open escalation, whose `recorded_at` is tz-aware.
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        seed_chunk(conn, "ch_c", graph_id="gr_1", at=t0)
    with chunk_unit(hub_store_connections(hub.engine), "ch_c") as unit:
        store.escalations.record_escalation(
            "ch_c",
            epoch=1,
            takeover_command="cd c && resume",
            at=t0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    # `2020-01-01T00:00:00` — valid ISO-8601, no timezone offset, well before the escalation.
    feed = _events(hub, since="2020-01-01T00:00:00")
    assert [e["kind"] for e in feed] == ["needs-human"]


def test_chunk_filtered_escalations_do_not_read_other_open_chunks(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    at = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_escalation", at=at)
        seed_chunk(conn, "ch_target", graph_id="gr_escalation", at=at)
    with chunk_unit(hub_store_connections(hub.engine), "ch_target") as unit:
        store.escalations.record_escalation(
            "ch_target",
            epoch=1,
            takeover_command="resume",
            at=at,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )

    def filtered() -> None:
        assert [row["chunk_id"] for row in _events(hub, chunk_id="ch_target")] == ["ch_target"]

    baseline = count_rows_read(hub.engine, filtered)
    for i in range(8):
        chunk_id = f"ch_other_{i}"
        with hub.engine.begin() as conn:
            seed_chunk(conn, chunk_id, graph_id="gr_escalation", at=at)
        with chunk_unit(hub_store_connections(hub.engine), chunk_id) as unit:
            store.escalations.record_escalation(
                chunk_id,
                epoch=1,
                takeover_command="resume",
                at=at,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=False,
                cause=None,
                detail=None,
                transaction=unit,
            )
    assert count_rows_read(hub.engine, filtered) == baseline
    assert len(_events(hub, severity="critical", limit=2)) == 2


def test_noncritical_and_runner_filtered_events_skip_escalation_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.support.scaffolding import resolve_default_tenant_with
    from winter_fleet.hub.domain.chunk.live_reads import OpenEscalationReads

    hub = build_hub(tmp_path)

    class NoEscalations:
        def list_open_escalations(self, **kwargs: object) -> NoReturn:
            raise AssertionError("escalation read should be skipped")

    resolve_default_tenant_with(hub, monkeypatch, {OpenEscalationReads: NoEscalations()})
    assert _events(hub, severity="warning") == []
    assert _events(hub, runner_id="r1") == []


def _seed_burst(hub: HubHarness, *, rows: int, ties: bool = False, kinds: tuple[str, ...] = ("worker-no-progress",)):
    """``rows`` event-log rows — optionally several sharing each instant — and one open escalation mid-burst."""
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=t0)
    for n in range(rows):
        store.events.record_event(
            severity=EventLogSeverity.WARNING,
            kind=kinds[n % len(kinds)],
            runner_id="r1",
            chunk_id="ch_a",
            lease_id=None,
            node_name=None,
            message=f"row-{n}",
            detail=None,
            at=t0 + timedelta(seconds=n // 3 if ties else n),
        )
    with chunk_unit(hub_store_connections(hub.engine), "ch_a") as unit:
        store.escalations.record_escalation(
            "ch_a",
            epoch=1,
            takeover_command="resume",
            at=t0 + timedelta(seconds=(rows // 3 if ties else rows) // 2),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    return t0


def _walk(hub: HubHarness, **params: str | int) -> list[list[dict[str, object]]]:
    pages: list[list[dict[str, object]]] = []
    cursor: str | None = None
    while True:
        query = {**params, **({"cursor": cursor} if cursor else {})}
        resp = hub.client.get("/api/events", params=query)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        pages.append(body["events"])
        cursor = body.get("next_cursor")
        if cursor is None:
            return pages
        assert len(pages) < 100


@pytest.mark.parametrize("ties", [False, True])
def test_following_next_cursor_reads_every_row_and_escalation_once_newest_first(tmp_path: Path, ties: bool) -> None:
    hub = build_hub(tmp_path)
    _seed_burst(hub, rows=25, ties=ties)
    pages = _walk(hub, limit=7)
    assert [len(p) for p in pages] == [7, 7, 7, 5]
    rows = [row for page in pages for row in page]
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids)) == 26
    assert sum(1 for row in rows if row["kind"] == "needs-human") == 1
    stamps = [(row["recorded_at"], row["id"]) for row in rows]
    assert stamps == sorted(stamps, reverse=True)


def test_an_exact_final_page_carries_no_next_cursor(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_burst(hub, rows=5)
    body = hub.client.get("/api/events", params={"limit": 6}).json()
    assert len(body["events"]) == 6
    assert body.get("next_cursor") is None
    assert hub.client.get("/api/events", params={"limit": 5}).json()["next_cursor"] is not None


def test_no_cursor_returns_the_newest_default_page(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_burst(hub, rows=205)
    page = hub.client.get("/api/events").json()
    assert len(page["events"]) == 200
    assert page["next_cursor"] is not None
    assert page["events"][0]["message"] == "row-204"


def test_until_is_exclusive_and_kind_is_an_exact_match(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    t0 = _seed_burst(hub, rows=10, kinds=("worker-no-progress", "attempt-failed"))
    until = iso_utc(t0 + timedelta(seconds=4))
    older = [row for page in _walk(hub, until=until) for row in page]
    assert {row["message"] for row in older if row["kind"] != "needs-human"} == {f"row-{n}" for n in range(4)}
    kinds = [row for page in _walk(hub, kind="attempt-failed", limit=2) for row in page]
    assert {row["kind"] for row in kinds} == {"attempt-failed"}
    assert len(kinds) == 5
    assert _events(hub, kind="no-such-kind") == []


def test_kind_needs_human_selects_only_the_escalations_and_filters_hold_per_page(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    t0 = _seed_burst(hub, rows=10)
    assert [row["kind"] for row in _events(hub, kind="needs-human")] == ["needs-human"]
    # The escalation sits at second 5; paging past it leaves it out, and `until` bounds it too.
    rows = [row for page in _walk(hub, limit=3, until=iso_utc(t0 + timedelta(seconds=5))) for row in page]
    assert all(row["kind"] != "needs-human" for row in rows)
    assert len(rows) == 5


def test_a_malformed_cursor_is_the_declared_422_problem(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    for cursor in ("not-a-cursor", "W10", "WyJ4IiwxXQ"):
        resp = hub.client.get("/api/events", params={"cursor": cursor})
        assert resp.status_code == 422, resp.text
        assert resp.headers["content-type"].startswith("application/problem+json")


def test_a_pages_statement_count_is_flat_as_the_log_grows(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_burst(hub, rows=5)

    def page() -> None:
        assert hub.client.get("/api/events", params={"limit": 3}).status_code == 200

    small = count_queries(hub.engine, page)
    store = chunk_stores(hub.engine, hub.clock)
    for n in range(60):
        store.events.record_event(
            severity=EventLogSeverity.INFO,
            kind="attempt-abandoned",
            runner_id="r1",
            chunk_id=None,
            lease_id=None,
            node_name=None,
            message=f"more-{n}",
            detail=None,
            at=hub.clock.now() + timedelta(seconds=100 + n),
        )
    assert count_queries(hub.engine, page) == small
