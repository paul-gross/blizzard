"""``GET``/``PUT /api/queue`` and ``GET``/``PUT /api/backlog`` (#104, ``bzh:ranking-is-per-list``).

The controller resolves every id before the domain ever sees a ``Chunk``
(``bzh:domain-takes-objects``). Backlog is the ``not_ready`` list's own counterpart,
ranked independently — never mixed with the ready queue's order."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    hub_store_connections,
    pointer_token,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Role
from winter_fleet.hub.store import schema as s


def _ingest(hub: HubHarness, n: int) -> str:
    pointer = {"source": "default", "ref": str(n)}
    resp = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]})
    assert resp.status_code == 201, resp.text
    chunk_id = resp.json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    hub.clock.advance(timedelta(seconds=1))  # distinct minted_at → deterministic FIFO
    return chunk_id


def _ingest_backlog(hub: HubHarness, n: int) -> str:
    """Ingest one chunk holding a distinct pointer and leave it ``not_ready``."""
    pointer = {"source": "default", "ref": str(n)}
    resp = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]})
    assert resp.status_code == 201, resp.text
    chunk_id = resp.json()["chunk_id"]
    hub.clock.advance(timedelta(seconds=1))  # distinct minted_at → deterministic FIFO
    return chunk_id


def _ids(entries: list[dict[str, Any]]) -> list[str]:
    return [e["chunk_id"] for e in entries]


def _ingest_tied(hub: HubHarness, n: int) -> list[str]:
    """Ingest and promote ``n`` chunks with no clock advance, so the ``chunk_id``
    tiebreak, not clock order, decides the ready queue's order."""
    ids: list[str] = []
    for i in range(n):
        pointer = {"source": "default", "ref": f"tied-{i}"}
        resp = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]})
        assert resp.status_code == 201, resp.text
        chunk_id = resp.json()["chunk_id"]
        assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        ids.append(chunk_id)
    return ids


def _ingest_backlog_tied(hub: HubHarness, n: int) -> list[str]:
    """Ingest ``n`` chunks with no clock advance, left ``not_ready``, so only the
    ``chunk_id`` tiebreak makes their order total."""
    ids: list[str] = []
    for i in range(n):
        pointer = {"source": "default", "ref": f"tied-backlog-{i}"}
        resp = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]})
        assert resp.status_code == 201, resp.text
        ids.append(resp.json()["chunk_id"])
    return ids


def _drain(hub: HubHarness, path: str, *, limit: int) -> list[dict[str, object]]:
    """Page through ``path`` with ``limit``, following ``next_cursor`` to exhaustion and
    concatenating every page's entries."""
    entries: list[dict[str, object]] = []
    cursor: str | None = None
    for _ in range(1000):  # generous bound on iterations for a small fixture
        params: dict[str, str] = {"limit": str(limit)}
        if cursor is not None:
            params["cursor"] = cursor
        resp = hub.client.get(path, params=params)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        entries.extend(body["entries"])
        cursor = body["next_cursor"]
        if cursor is None:
            return entries
    raise AssertionError("did not exhaust the pages in time")


# --- GET /api/queue ---------------------------------------------------------


def test_get_queue_returns_the_ordered_ready_view(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    resp = hub.client.get("/api/queue")
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [a, b, c]


def test_a_chunk_minted_long_ago_but_promoted_last_still_sorts_last(tmp_path: Path) -> None:
    # An un-moved chunk's fallback sort key is its promotion instant, not
    # its mint instant, so a late-promoted chunk sits at the tail, not mid-queue.
    hub = build_hub(tmp_path)
    old_pointer = {"source": "default", "ref": "old"}
    old = hub.client.post("/api/chunks", json={"tokens": [pointer_token(old_pointer)]}).json()["chunk_id"]
    hub.clock.advance(timedelta(days=30))  # old was minted long before anything else

    a, b = _ingest(hub, 1), _ingest(hub, 2)  # minted and promoted well after `old`
    assert hub.client.post(f"/api/chunks/{old}/promote").status_code == 202  # promoted last

    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [a, b, old]


def test_re_promoting_an_already_ready_chunk_does_not_move_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)

    # Re-promote the head of the queue — a double board click, a CLI retry — and confirm
    # it stays exactly where it was rather than being shoved to the tail.
    assert hub.client.post(f"/api/chunks/{a}/promote").status_code == 202
    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [a, b, c]


# --- PUT /api/queue — whole-order replace -----------------------------------


def test_put_queue_replaces_the_whole_order(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    resp = hub.client.put("/api/queue", json={"chunk_ids": [c, a, b]})
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [c, a, b]
    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [c, a, b]


def test_put_queue_is_idempotent(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    order = {"chunk_ids": [b, c, a]}
    first = hub.client.put("/api/queue", json=order)
    second = hub.client.put("/api/queue", json=order)
    assert first.json() == second.json()
    assert _ids(second.json()["entries"]) == [b, c, a]


def test_put_queue_appends_unlisted_ready_chunks_after_the_named_ones(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    # Only name b — a and c are unlisted and keep their relative FIFO order at the tail.
    resp = hub.client.put("/api/queue", json={"chunk_ids": [b]})
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [b, a, c]


def test_put_queue_naming_a_non_ready_chunk_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b = _ingest(hub, 1), _ingest(hub, 2)
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": a, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    resp = hub.client.put("/api/queue", json={"chunk_ids": [a, b]})
    assert resp.status_code == 409
    assert a in resp.json()["detail"]
    # Rejected wholesale — b's ready order is untouched by the failed attempt.
    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [b]


def test_put_queue_naming_an_unknown_chunk_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _ingest(hub, 1)
    resp = hub.client.put("/api/queue", json={"chunk_ids": ["ch_nope"]})
    assert resp.status_code == 409
    assert "ch_nope" in resp.json()["detail"]


def test_put_queue_duplicate_ids_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a = _ingest(hub, 1)
    resp = hub.client.put("/api/queue", json={"chunk_ids": [a, a]})
    assert resp.status_code == 422


# --- POST /api/queue/position — single-chunk fractional reorder -----


def _position_row_count(hub: HubHarness) -> int:
    with hub.engine.connect() as conn:
        return conn.execute(hub_store_connections(hub.engine).select(s.queue_positions, func.count())).scalar_one()


def test_post_queue_position_inserts_between_two_neighbours(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    before = _position_row_count(hub)

    resp = hub.client.post("/api/queue/position", json={"chunk_id": c, "after_chunk_id": a})

    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [a, c, b]
    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [a, c, b]
    assert _position_row_count(hub) == before + 1


def test_post_queue_position_with_null_after_moves_to_the_top(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    before = _position_row_count(hub)

    resp = hub.client.post("/api/queue/position", json={"chunk_id": c, "after_chunk_id": None})

    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [c, a, b]
    assert _position_row_count(hub) == before + 1


def test_post_queue_position_after_the_last_chunk_moves_to_the_bottom(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    before = _position_row_count(hub)

    resp = hub.client.post("/api/queue/position", json={"chunk_id": a, "after_chunk_id": c})

    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [b, c, a]
    assert _position_row_count(hub) == before + 1


def test_post_queue_position_naming_a_non_ready_chunk_id_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b = _ingest(hub, 1), _ingest(hub, 2)
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": a, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    resp = hub.client.post("/api/queue/position", json={"chunk_id": a, "after_chunk_id": b})
    assert resp.status_code == 409
    assert a in resp.json()["detail"]


def test_post_queue_position_naming_a_non_ready_after_chunk_id_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b = _ingest(hub, 1), _ingest(hub, 2)
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": b, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    resp = hub.client.post("/api/queue/position", json={"chunk_id": a, "after_chunk_id": b})
    assert resp.status_code == 409
    assert b in resp.json()["detail"]


def test_post_queue_position_self_anchor_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a = _ingest(hub, 1)
    resp = hub.client.post("/api/queue/position", json={"chunk_id": a, "after_chunk_id": a})
    assert resp.status_code == 422


# --- GET/PUT /api/backlog, POST /api/backlog/position — the not_ready list's own reorder
# surface, ranked independently of the ready queue (``bzh:ranking-is-per-list``) ---------


def test_get_backlog_returns_the_ordered_not_ready_view(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest_backlog(hub, 1), _ingest_backlog(hub, 2), _ingest_backlog(hub, 3)
    resp = hub.client.get("/api/backlog")
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [a, b, c]


def test_put_backlog_replaces_the_whole_order(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest_backlog(hub, 1), _ingest_backlog(hub, 2), _ingest_backlog(hub, 3)
    resp = hub.client.put("/api/backlog", json={"chunk_ids": [c, a, b]})
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [c, a, b]
    assert _ids(hub.client.get("/api/backlog").json()["entries"]) == [c, a, b]


def test_put_backlog_appends_unlisted_not_ready_chunks_after_the_named_ones(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest_backlog(hub, 1), _ingest_backlog(hub, 2), _ingest_backlog(hub, 3)
    resp = hub.client.put("/api/backlog", json={"chunk_ids": [b]})
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [b, a, c]


def test_put_backlog_duplicate_ids_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a = _ingest_backlog(hub, 1)
    resp = hub.client.put("/api/backlog", json={"chunk_ids": [a, a]})
    assert resp.status_code == 422


def test_post_backlog_position_inserts_between_two_neighbours(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest_backlog(hub, 1), _ingest_backlog(hub, 2), _ingest_backlog(hub, 3)
    resp = hub.client.post("/api/backlog/position", json={"chunk_id": c, "after_chunk_id": a})
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [a, c, b]
    assert _ids(hub.client.get("/api/backlog").json()["entries"]) == [a, c, b]


def test_post_backlog_position_self_anchor_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a = _ingest_backlog(hub, 1)
    resp = hub.client.post("/api/backlog/position", json={"chunk_id": a, "after_chunk_id": a})
    assert resp.status_code == 422


# --- GET /api/queue, GET /api/backlog — keyset pagination ------------


def test_get_queue_pages_with_mint_time_ties_match_the_full_order(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    tied = _ingest_tied(hub, 2)
    hub.clock.advance(timedelta(seconds=1))
    rest = [_ingest(hub, i) for i in range(3, 6)]

    full = hub.client.get("/api/queue", params={"limit": "1000"})
    assert full.status_code == 200, full.text
    full_body = full.json()
    assert full_body["next_cursor"] is None
    assert set(_ids(full_body["entries"])) == set(tied) | set(rest)

    paged = _drain(hub, "/api/queue", limit=1)
    full_pairs = [(e["chunk_id"], e["position"]) for e in full_body["entries"]]
    paged_pairs = [(e["chunk_id"], e["position"]) for e in paged]
    assert paged_pairs == full_pairs


def test_get_backlog_pages_with_mint_time_ties_match_the_full_order(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    tied = _ingest_backlog_tied(hub, 2)
    hub.clock.advance(timedelta(seconds=1))
    rest = [_ingest_backlog(hub, i) for i in range(3, 6)]

    full = hub.client.get("/api/backlog", params={"limit": "1000"})
    assert full.status_code == 200, full.text
    full_body = full.json()
    assert full_body["next_cursor"] is None
    assert set(_ids(full_body["entries"])) == set(tied) | set(rest)

    paged = _drain(hub, "/api/backlog", limit=1)
    full_pairs = [(e["chunk_id"], e["position"]) for e in full_body["entries"]]
    paged_pairs = [(e["chunk_id"], e["position"]) for e in paged]
    assert paged_pairs == full_pairs


@pytest.mark.parametrize("path", ["/api/queue", "/api/backlog"])
def test_a_limit_over_the_ceiling_is_422(tmp_path: Path, path: str) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get(path, params={"limit": "1001"})
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("path", ["/api/queue", "/api/backlog"])
def test_a_limit_of_zero_is_422(tmp_path: Path, path: str) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get(path, params={"limit": "0"})
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("path", ["/api/queue", "/api/backlog"])
def test_a_malformed_cursor_is_422(tmp_path: Path, path: str) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get(path, params={"cursor": "not-valid-base64!!!"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == "malformed cursor"


def test_get_queue_next_cursor_is_set_mid_list_and_null_on_the_last_page(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)

    first = hub.client.get("/api/queue", params={"limit": "2"})
    assert first.status_code == 200, first.text
    assert _ids(first.json()["entries"]) == [a, b]
    cursor = first.json()["next_cursor"]
    assert cursor is not None

    second = hub.client.get("/api/queue", params={"limit": "2", "cursor": cursor})
    assert second.status_code == 200, second.text
    assert _ids(second.json()["entries"]) == [c]
    assert second.json()["next_cursor"] is None


def test_get_backlog_next_cursor_is_set_mid_list_and_null_on_the_last_page(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest_backlog(hub, 1), _ingest_backlog(hub, 2), _ingest_backlog(hub, 3)

    first = hub.client.get("/api/backlog", params={"limit": "2"})
    assert first.status_code == 200, first.text
    assert _ids(first.json()["entries"]) == [a, b]
    cursor = first.json()["next_cursor"]
    assert cursor is not None

    second = hub.client.get("/api/backlog", params={"limit": "2", "cursor": cursor})
    assert second.status_code == 200, second.text
    assert _ids(second.json()["entries"]) == [c]
    assert second.json()["next_cursor"] is None


# --- Cross-list refusal — each route resolves candidates against its own list only,
# naming both lists in the refusal (``bzh:ranking-is-per-list``) ------------------------


def test_put_queue_naming_a_not_ready_chunk_is_409_naming_both_lists(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    ready = _ingest(hub, 1)
    backlog = _ingest_backlog(hub, 2)
    resp = hub.client.put("/api/queue", json={"chunk_ids": [ready, backlog]})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert backlog in detail
    assert "ready" in detail
    assert "not_ready" in detail


def test_put_backlog_naming_a_ready_chunk_is_409_naming_both_lists(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    backlog = _ingest_backlog(hub, 1)
    ready = _ingest(hub, 2)
    resp = hub.client.put("/api/backlog", json={"chunk_ids": [backlog, ready]})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert ready in detail
    assert "ready" in detail
    assert "not_ready" in detail


def test_post_backlog_position_naming_a_ready_chunk_id_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    backlog = _ingest_backlog(hub, 1)
    ready = _ingest(hub, 2)
    resp = hub.client.post("/api/backlog/position", json={"chunk_id": ready, "after_chunk_id": backlog})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert ready in detail
    assert "not_ready" in detail
    assert "ready" in detail


def test_post_queue_position_naming_a_not_ready_after_chunk_id_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    ready = _ingest(hub, 1)
    backlog = _ingest_backlog(hub, 2)
    resp = hub.client.post("/api/queue/position", json={"chunk_id": ready, "after_chunk_id": backlog})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert backlog in detail
    assert "ready" in detail
    assert "not_ready" in detail


# --- Backlog permission — read under FLEET_VIEW like the ready queue, reordered under QUEUE_REORDER ---------


def test_a_guest_reads_the_backlog_in_its_order_and_is_refused_its_reorder(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin_token = seed_session(hub, seed_user(hub, username="root", role=Role.ADMIN))
    admin = {"Cookie": f"bz_session={admin_token}"}
    a = hub.client.post("/api/chunks", json={"tokens": ["default:b1"]}, headers=admin).json()["chunk_id"]
    b = hub.client.post("/api/chunks", json={"tokens": ["default:b2"]}, headers=admin).json()["chunk_id"]
    reorder = hub.client.put("/api/backlog", json={"chunk_ids": [b, a]}, headers=admin)
    assert reorder.status_code == 200, reorder.text
    guest = {"Cookie": f"bz_session={seed_session(hub, seed_user(hub, username='reader', role=Role.GUEST))}"}

    read = hub.client.get("/api/backlog", headers=guest)

    assert read.status_code == 200, read.text
    assert _ids(read.json()["entries"]) == [b, a]
    assert hub.client.put("/api/backlog", json={"chunk_ids": [a, b]}, headers=guest).status_code == 403
    assert (
        hub.client.post(
            "/api/backlog/position", json={"chunk_id": a, "after_chunk_id": None}, headers=guest
        ).status_code
        == 403
    )
    assert _ids(hub.client.get("/api/backlog", headers=guest).json()["entries"]) == [b, a]


# --- Promotion still lands a backlog-ranked chunk at the ready tail —
# now that queue_positions() carries both lists' facts -------------------------------


def test_promoting_a_backlog_reordered_chunk_still_lands_it_at_the_ready_tail(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b = _ingest(hub, 1), _ingest(hub, 2)  # already ready, ahead of everything below
    x, y = _ingest_backlog(hub, 3), _ingest_backlog(hub, 4)

    # Rank y ahead of x in the backlog — an explicit, small position fact — before
    # either is promoted.
    resp = hub.client.post("/api/backlog/position", json={"chunk_id": y, "after_chunk_id": None})
    assert resp.status_code == 200, resp.text
    assert _ids(hub.client.get("/api/backlog").json()["entries"]) == [y, x]

    # y's backlog rank must not leak into the ready queue: promoting it lands it at the
    # tail, behind the already-ready a/b, not ahead of them by its small backlog position.
    assert hub.client.post(f"/api/chunks/{y}/promote").status_code == 202
    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [a, b, y]


def test_a_chunk_promoted_while_positioned_chunks_are_paused_lands_behind_them_on_resume(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, x, z = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3), _ingest(hub, 4)
    assert hub.client.put("/api/queue", json={"chunk_ids": [a, b, x, z]}).status_code == 200
    assert hub.client.post("/api/queue/position", json={"chunk_id": z, "after_chunk_id": x}).status_code == 200
    for chunk_id in (x, z):
        assert hub.client.post(f"/api/chunks/{chunk_id}/pause", json={"by": "alice"}).status_code == 202

    y = _ingest(hub, 5)
    for chunk_id in (x, z):
        assert hub.client.post(f"/api/chunks/{chunk_id}/resume", json={"by": "alice"}).status_code == 202

    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [a, b, x, z, y]


def test_a_ready_queue_reorder_survives_a_later_promote(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    assert hub.client.put("/api/queue", json={"chunk_ids": [c, a, b]}).status_code == 200

    d = _ingest(hub, 4)

    assert _ids(hub.client.get("/api/queue").json()["entries"]) == [c, a, b, d]


def test_reordering_either_list_writes_no_activity_row(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a, b, c = _ingest(hub, 1), _ingest(hub, 2), _ingest(hub, 3)
    x, y = _ingest_backlog(hub, 4), _ingest_backlog(hub, 5)
    before = hub.client.get("/api/activity").json()

    assert hub.client.put("/api/queue", json={"chunk_ids": [c, b, a]}).status_code == 200
    assert hub.client.post("/api/queue/position", json={"chunk_id": a, "after_chunk_id": None}).status_code == 200
    assert hub.client.put("/api/backlog", json={"chunk_ids": [y, x]}).status_code == 200
    assert hub.client.post("/api/backlog/position", json={"chunk_id": x, "after_chunk_id": None}).status_code == 200

    assert hub.client.get("/api/activity").json() == before


# --- Runner principal is still rejected on every route in this router -------


def test_runner_bearer_token_is_rejected_on_get_and_put_queue(tmp_path: Path) -> None:
    from tests.support.hub_request_auth import bearer, seed_enrolled

    token = seed_enrolled(tmp_path)
    hub = build_hub(tmp_path)
    assert hub.client.get("/api/queue", headers=bearer(token)).status_code == 403
    assert hub.client.put("/api/queue", json={"chunk_ids": []}, headers=bearer(token)).status_code == 403
    assert hub.client.get("/api/backlog", headers=bearer(token)).status_code == 403
    assert hub.client.put("/api/backlog", json={"chunk_ids": []}, headers=bearer(token)).status_code == 403


# --- POST /api/queue/placement, POST /api/backlog/placement — the five placement forms ---------------------------

_LISTS = [
    pytest.param("/api/queue", _ingest, _ingest_backlog, id="queue"),
    pytest.param("/api/backlog", _ingest_backlog, _ingest, id="backlog"),
]


def _place(hub: HubHarness, path: str, chunk_id: str, placement: dict[str, Any]) -> Any:
    return hub.client.post(f"{path}/placement", json={"chunk_id": chunk_id, "placement": placement})


def _order(hub: HubHarness, path: str) -> list[str]:
    resp = hub.client.get(path)
    assert resp.status_code == 200, resp.text
    return _ids(resp.json()["entries"])


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
@pytest.mark.parametrize(
    ("placement", "expected"),
    [
        ({"kind": "front"}, "dabc"),
        ({"kind": "after", "anchor_chunk_id": "a"}, "adbc"),
        ({"kind": "before", "anchor_chunk_id": "c"}, "abdc"),
        ({"kind": "between", "after_chunk_id": "a", "before_chunk_id": "c"}, None),
        ({"kind": "gap", "after_chunk_id": "b", "before_chunk_id": "c"}, "abdc"),
        ({"kind": "gap", "after_chunk_id": None, "before_chunk_id": "a"}, "dabc"),
        ({"kind": "gap", "after_chunk_id": "c", "before_chunk_id": None}, "abcd"),
    ],
)
def test_each_placement_form_lands_the_chunk_where_it_names(
    tmp_path: Path, path: str, member: Any, _other: Any, placement: dict[str, Any], expected: str | None
) -> None:
    hub = build_hub(tmp_path)
    ids = dict(zip("abcd", (member(hub, n) for n in range(4)), strict=True))
    named = {key: ids[value] if isinstance(value, str) and value in ids else value for key, value in placement.items()}
    resp = _place(hub, path, ids["d"], named)
    assert resp.status_code == 200, resp.text
    order = _ids(resp.json()["entries"])
    assert order == _order(hub, path)
    if expected is None:
        # Strictly between a and c; b keeps its place beside them.
        assert order.index(ids["a"]) < order.index(ids["d"]) < order.index(ids["c"])
        assert [i for i in order if i != ids["d"]] == [ids["a"], ids["b"], ids["c"]]
    else:
        assert order == [ids[letter] for letter in expected]


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
def test_a_placement_onto_its_own_anchor_is_422(tmp_path: Path, path: str, member: Any, _other: Any) -> None:
    hub = build_hub(tmp_path)
    a, b = member(hub, 1), member(hub, 2)
    resp = _place(hub, path, a, {"kind": "between", "after_chunk_id": a, "before_chunk_id": b})
    assert resp.status_code == 422, resp.text
    assert resp.json()["type"] == "urn:blizzard:problem:self-anchored-move"
    assert resp.json()["status"] == 422
    after = _place(hub, path, a, {"kind": "after", "anchor_chunk_id": a})
    assert after.status_code == 422, after.text
    assert after.json()["detail"] == "a placement anchor must not equal chunk_id"


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
@pytest.mark.parametrize("kind", ["between", "gap"])
def test_a_placement_naming_one_chunk_as_both_bounds_is_422(
    tmp_path: Path, path: str, member: Any, _other: Any, kind: str
) -> None:
    hub = build_hub(tmp_path)
    a, b = member(hub, 1), member(hub, 2)
    before = _order(hub, path)
    resp = _place(hub, path, b, {"kind": kind, "after_chunk_id": a, "before_chunk_id": a})
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["type"] == "urn:blizzard:problem:equal-placement-bounds"
    assert body["status"] == 422
    assert a in body["detail"]
    assert _order(hub, path) == before


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
def test_reversed_bounds_are_409_and_nothing_moves(tmp_path: Path, path: str, member: Any, _other: Any) -> None:
    hub = build_hub(tmp_path)
    a, b, c = member(hub, 1), member(hub, 2), member(hub, 3)
    before = _order(hub, path)
    resp = _place(hub, path, b, {"kind": "between", "after_chunk_id": c, "before_chunk_id": a})
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["type"] == "urn:blizzard:problem:placement-bounds-reversed"
    assert body["status"] == 409
    assert a in body["detail"]
    assert c in body["detail"]
    assert _order(hub, path) == before


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
@pytest.mark.parametrize(
    ("after", "before"), [("a", "c"), (None, "b"), ("a", None)], ids=["between-members", "head", "tail"]
)
def test_a_gap_whose_edges_are_not_neighbours_is_409_and_nothing_moves(
    tmp_path: Path, path: str, member: Any, _other: Any, after: str | None, before: str | None
) -> None:
    hub = build_hub(tmp_path)
    ids = dict(zip("abcd", (member(hub, n) for n in range(4)), strict=True))
    order_before = _order(hub, path)
    resp = _place(
        hub,
        path,
        ids["d"],
        {
            "kind": "gap",
            "after_chunk_id": ids[after] if after else None,
            "before_chunk_id": ids[before] if before else None,
        },
    )
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["type"] == "urn:blizzard:problem:placement-gap-not-adjacent"
    assert body["status"] == 409
    assert _order(hub, path) == order_before


@pytest.mark.parametrize(("path", "member", "other"), _LISTS)
@pytest.mark.parametrize("where", ["chunk", "anchor"])
def test_a_placement_naming_a_chunk_of_the_other_list_is_409(
    tmp_path: Path, path: str, member: Any, other: Any, where: str
) -> None:
    hub = build_hub(tmp_path)
    inside, outside = member(hub, 1), other(hub, 2)
    moving, anchor = (outside, inside) if where == "chunk" else (inside, outside)
    resp = _place(hub, path, moving, {"kind": "after", "anchor_chunk_id": anchor})
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["type"] == "urn:blizzard:problem:not-in-list"
    assert outside in body["detail"]


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
def test_a_placement_naming_an_unknown_chunk_is_409(tmp_path: Path, path: str, member: Any, _other: Any) -> None:
    hub = build_hub(tmp_path)
    a = member(hub, 1)
    resp = _place(hub, path, a, {"kind": "gap", "after_chunk_id": "ch_missing", "before_chunk_id": None})
    assert resp.status_code == 409, resp.text
    assert resp.json()["type"] == "urn:blizzard:problem:not-in-list"


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
@pytest.mark.parametrize(
    "placement",
    [
        {"kind": "after"},
        {"kind": "front", "anchor_chunk_id": "x"},
        {"kind": "between", "after_chunk_id": "x"},
        {"kind": "gap", "after_chunk_id": None},
        {"kind": "sideways"},
    ],
    ids=["missing-anchor", "extra-field", "missing-bound", "missing-gap-edge", "unknown-kind"],
)
def test_a_malformed_placement_form_is_422(
    tmp_path: Path, path: str, member: Any, _other: Any, placement: dict[str, Any]
) -> None:
    hub = build_hub(tmp_path)
    a = member(hub, 1)
    resp = _place(hub, path, a, placement)
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("path", ["/api/queue", "/api/backlog"])
def test_a_placement_request_with_an_unknown_field_is_422(tmp_path: Path, path: str) -> None:
    hub = build_hub(tmp_path)
    a = (_ingest if path == "/api/queue" else _ingest_backlog)(hub, 1)
    resp = hub.client.post(
        f"{path}/placement", json={"chunk_id": a, "placement": {"kind": "front"}, "after_chunk_id": None}
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize(("path", "member", "_other"), _LISTS)
def test_a_legacy_position_body_still_lands_after_its_anchor_and_ignores_unknown_fields(
    tmp_path: Path, path: str, member: Any, _other: Any
) -> None:
    hub = build_hub(tmp_path)
    a, b, c = member(hub, 1), member(hub, 2), member(hub, 3)
    resp = hub.client.post(
        f"{path}/position", json={"chunk_id": c, "after_chunk_id": a, "placement": {"kind": "front"}}
    )
    assert resp.status_code == 200, resp.text
    assert _ids(resp.json()["entries"]) == [a, c, b]
    self_anchor = hub.client.post(f"{path}/position", json={"chunk_id": a, "after_chunk_id": a})
    assert self_anchor.status_code == 422
    assert self_anchor.json()["detail"] == "after_chunk_id must not equal chunk_id"
