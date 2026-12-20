"""``GET /api/activity`` — the board's Event log backfill on page load
(component tier).

Proves the route's own contract off a real, migrated hub app: the default 24h/200
window, ``since``/``limit`` handling, newest-first ordering, and the same auth gating
``GET /api/events`` carries, including a runner's bearer token rejection."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.support.hub_request_auth import bearer, seed_enrolled
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    chunk_stores,
    count_queries,
    count_rows_read,
    hub_store_connections,
    most_bound_per_statement,
    seed_chunk,
    seed_graph,
    seed_promote,
    seed_runner,
)
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.store.internal.chunk_rows import record_deleted_row


def _activity(hub: HubHarness, **params: str | int) -> list[dict[str, Any]]:
    resp = hub.client.get("/api/activity", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["activity"]


def test_default_window_is_24h(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0 - timedelta(hours=30))
        seed_chunk(conn, "ch_old", graph_id="gr_1", at=t0 - timedelta(hours=25))
        seed_chunk(conn, "ch_new", graph_id="gr_1", at=t0 - timedelta(hours=1))

    chunk_ids = {row["chunk_id"] for row in _activity(hub)}
    assert "ch_new" in chunk_ids
    assert "ch_old" not in chunk_ids


def test_default_limit_is_200(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        for i in range(210):
            seed_chunk(conn, f"ch_{i}", graph_id="gr_1", at=t0 + timedelta(seconds=i))

    assert len(_activity(hub)) == 200


def test_explicit_since_narrows(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=t0)  # "minted" at t0
    seed_promote(store, hub.engine, "ch_a", at=t0 + timedelta(seconds=1))
    store.lifecycle.record_pause("ch_a", paused=True, by="alice", at=t0 + timedelta(seconds=5))

    narrow = _activity(hub, since=iso_utc(t0 + timedelta(seconds=3)))
    causes = {row["cause"] for row in narrow if row["type"] == "chunk-changed"}
    assert causes == {"paused"}


def test_limit_out_of_bounds_422s(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.get("/api/activity", params={"limit": 0}).status_code == 422
    assert hub.client.get("/api/activity", params={"limit": 1001}).status_code == 422
    assert hub.client.get("/api/activity", params={"limit": 200}).status_code == 200
    assert hub.client.get("/api/activity", params={"limit": 201}).status_code == 422


def test_naive_since_is_coerced_not_raised(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get("/api/activity", params={"since": "2020-01-01T00:00:00"})
    assert resp.status_code == 200


def test_rows_come_back_newest_first(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=t0)
    seed_promote(store, hub.engine, "ch_a", at=t0 + timedelta(seconds=1))
    store.lifecycle.record_pause("ch_a", paused=True, by="alice", at=t0 + timedelta(seconds=2))
    store.lifecycle.record_pause("ch_a", paused=False, by="alice", at=t0 + timedelta(seconds=3))

    feed = _activity(hub)
    ats = [row["at"] for row in feed]
    assert ats == sorted(ats, reverse=True)


def test_events_are_capped_by_recency_not_severity(tmp_path: Path) -> None:
    """The feed's event source is pure-recency — with more in-window rows than ``limit``, the newest survive
    even when an older row outranks them by severity."""
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
    oldest_critical_id = store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="runner-a",
        chunk_id=None,
        lease_id=None,
        node_name=None,
        message="oldest, most severe",
        detail=None,
        at=t0,
    )
    newer_info_id_1 = store.events.record_event(
        severity=EventLogSeverity.INFO,
        kind="work-item-closed",
        runner_id=None,
        chunk_id=None,
        lease_id=None,
        node_name=None,
        message="newer, less severe, first",
        detail=None,
        at=t0 + timedelta(seconds=1),
    )
    newer_info_id_2 = store.events.record_event(
        severity=EventLogSeverity.INFO,
        kind="work-item-closed",
        runner_id=None,
        chunk_id=None,
        lease_id=None,
        node_name=None,
        message="newer, less severe, second",
        detail=None,
        at=t0 + timedelta(seconds=2),
    )

    rows = _activity(hub, limit=2)
    event_keys = {r["key"] for r in rows if r["type"] == "event-logged"}
    assert event_keys == {f"event_log:{newer_info_id_1}", f"event_log:{newer_info_id_2}"}
    assert f"event_log:{oldest_critical_id}" not in event_keys


def test_deleted_chunks_events_are_excluded_but_runner_scoped_events_survive(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    t0 = hub.clock.now()
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=t0)
        seed_chunk(conn, "ch_deleted", graph_id="gr_1", at=t0)
    deleted_chunk_event_id = store.events.record_event(
        severity=EventLogSeverity.CRITICAL,
        kind="worker-lost",
        runner_id="runner-a",
        chunk_id="ch_deleted",
        lease_id=None,
        node_name=None,
        message="deleted chunk's own event",
        detail=None,
        at=t0 + timedelta(seconds=1),
    )
    runner_scoped_event_id = store.events.record_event(
        severity=EventLogSeverity.INFO,
        kind="work-item-closed",
        runner_id="runner-a",
        chunk_id=None,
        lease_id=None,
        node_name=None,
        message="runner-scoped event",
        detail=None,
        at=t0 + timedelta(seconds=2),
    )
    with hub_store_connections(hub.engine).write("seed") as conn:
        record_deleted_row(conn, "ch_deleted", by="alice", at=t0 + timedelta(seconds=3))

    rows = _activity(hub)
    event_keys = {r["key"] for r in rows if r["type"] == "event-logged"}
    assert f"event_log:{deleted_chunk_event_id}" not in event_keys
    assert f"event_log:{runner_scoped_event_id}" in event_keys
    deletion_rows = [r for r in rows if r["type"] == "chunk-changed" and r["cause"] == "deleted"]
    assert len(deletion_rows) == 1
    assert deletion_rows[0]["chunk_id"] == "ch_deleted"


def test_a_legacy_severity_outside_the_vocabulary_is_served_narrowed_to_its_kinds_declared_one(
    tmp_path: Path,
) -> None:
    """No migration: a pre-fix hub once wrote ``severity="error"`` for
    ``hub-node-unroutable-outcome``; the store adapter narrows a persisted row like it at
    the read boundary instead, to the severity its kind now declares."""
    hub = build_hub(tmp_path)
    store = chunk_stores(hub.engine, hub.clock)
    store.events.record_event(
        severity="error",  # pyright: ignore[reportArgumentType]  # a legacy, since-fixed value
        kind="hub-node-unroutable-outcome",
        runner_id="hub",
        chunk_id=None,
        lease_id=None,
        node_name=None,
        message="legacy row",
        detail=None,
        at=hub.clock.now(),
    )

    rows = _activity(hub)
    events = [r for r in rows if r["type"] == "event-logged"]
    assert len(events) == 1
    assert events[0]["severity"] == "critical"


def test_runner_bearer_token_is_rejected(tmp_path: Path) -> None:
    token = seed_enrolled(tmp_path)
    hub = build_hub(tmp_path)

    resp = hub.client.get("/api/activity", headers=bearer(token))
    assert resp.status_code == 403


#: Each feed route's response field holding its rows.
_ROWS = {"/api/activity": "activity", "/api/events": "events"}


def _log_runner_events(hub: HubHarness, runner_ids: list[str]) -> None:
    """One runner-scoped ``event_log`` row per runner id, a second apart in the given order."""
    events = chunk_stores(hub.engine, hub.clock).events
    for runner_id in runner_ids:
        events.record_event(
            severity=EventLogSeverity.WARNING,
            kind=f"seen-{runner_id}",
            runner_id=runner_id,
            chunk_id=None,
            lease_id=None,
            node_name=None,
            message="runner-scoped",
            detail=None,
            at=hub.clock.now(),
        )
        hub.clock.advance(timedelta(seconds=1))


def test_the_feed_reads_the_same_statements_and_rows_however_deep_the_event_history(tmp_path: Path) -> None:
    """Event history past ``limit`` costs the feed nothing: statements and rows read stay equal."""
    (tmp_path / "shallow").mkdir()
    (tmp_path / "deep").mkdir()
    shallow = build_hub(tmp_path / "shallow")
    deep = build_hub(tmp_path / "deep")
    _log_runner_events(shallow, ["r-a"] * 8)
    _log_runner_events(deep, ["r-a"] * 40)

    def read(hub: HubHarness) -> object:
        return _activity(hub, limit=5)

    assert count_queries(shallow.engine, lambda: read(shallow)) == count_queries(deep.engine, lambda: read(deep))
    assert count_rows_read(shallow.engine, lambda: read(shallow)) == count_rows_read(deep.engine, lambda: read(deep))


def test_a_lensed_feed_binds_its_serving_runners_per_batch_and_answers_as_one_statement_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With more runners serving the project than one batch holds, ``GET /api/activity`` and ``GET /api/events``
    bind at most a batch of runner ids per statement and still answer the lens's newest rows, cut to ``limit``."""
    hub = build_hub(tmp_path)
    runners = [f"r-{i}" for i in range(5)]
    for runner_id in runners:
        seed_runner(hub, runner_id, projects=("default",), register=False)
    _log_runner_events(hub, [*runners, *reversed(runners), *runners])

    def keys(path: str, field: str) -> list[Any]:
        resp = hub.client.get(path, params={"project": "default", "limit": 6})
        assert resp.status_code == 200, resp.text
        return [row[field] for row in resp.json()[_ROWS[path]]]

    def answers() -> tuple[list[Any], list[Any]]:
        return keys("/api/activity", "key"), keys("/api/events", "id")

    unbatched = answers()
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 2)
    batched: list[tuple[list[Any], list[Any]]] = []

    assert most_bound_per_statement(hub.engine, lambda: batched.append(answers()), runners) <= 2
    assert batched[0] == unbatched
    activity_keys, event_ids = unbatched
    assert len(activity_keys) == len(event_ids) == 6
    assert [f"event_log:{i}" for i in event_ids] == activity_keys
    assert event_ids == sorted(event_ids, reverse=True)
