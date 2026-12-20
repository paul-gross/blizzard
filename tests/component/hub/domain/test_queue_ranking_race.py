"""A ranking decision lands on the list its own write read (component tier).

A competing ranking write committing between a decision's read and its write would stamp a slot from an order that
no longer exists. Each test holds the first request at its position write, or runs the competitor just before its
unit, and asserts the two commit as some serial order — or a strict gap made stale is refused with nothing written.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.support.scaffolding import HubHarness, build_hub, chunk_stores, pointer_token, ranking_unit
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.queue import BACKLOG_RANKING_LOCK
from winter_fleet.hub.domain.operations.promote import PromoteService
from winter_fleet.hub.domain.operations.queue import QueueService, RankedOrder
from winter_fleet.hub.store.internal.chunk_queue_store import ChunkQueueStore

#: How long the held request waits for its competitor to commit before writing anyway.
_COMPETITOR_WINDOW_SECONDS = 1.0


def _ingest_backlog(hub: HubHarness, n: int) -> str:
    pointer = {"source": "default", "ref": str(n)}
    resp = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]})
    assert resp.status_code == 201, resp.text
    hub.clock.advance(timedelta(seconds=1))
    return str(resp.json()["chunk_id"])


def _ingest_ready(hub: HubHarness, n: int) -> str:
    chunk_id = _ingest_backlog(hub, n)
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    return chunk_id


def _order(hub: HubHarness, path: str, names: dict[str, str]) -> list[str]:
    """``path``'s list in order, each chunk read as its name in ``names`` (name to chunk id)."""
    resp = hub.client.get(path)
    assert resp.status_code == 200, resp.text
    by_id = {chunk_id: name for name, chunk_id in names.items()}
    return [by_id[entry["chunk_id"]] for entry in resp.json()["entries"]]


def _ready_order(hub: HubHarness, names: dict[str, str]) -> list[str]:
    return _order(hub, "/api/queue", names)


def _backlog_order(hub: HubHarness, names: dict[str, str]) -> list[str]:
    return _order(hub, "/api/backlog", names)


def _move(hub: HubHarness, path: str, chunk_id: str, after_chunk_id: str | None) -> int:
    return hub.client.post(path, json={"chunk_id": chunk_id, "after_chunk_id": after_chunk_id}).status_code


class _Competitor:
    """Holds the first request at its first call to the queue store's position ``write`` and runs
    ``request`` on a second thread meanwhile, waiting up to :data:`_COMPETITOR_WINDOW_SECONDS` for it
    to commit."""

    def __init__(self, request: Callable[[], int]) -> None:
        self._request = request
        self._fired = False
        self.status: int | None = None
        self.committed_inside_window = False
        self.thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        self.status = self._request()

    def hold(self, monkeypatch: pytest.MonkeyPatch, write: str = "record_queue_positions") -> None:
        original = getattr(ChunkQueueStore, write)

        def held(store: ChunkQueueStore, *args: Any, **kwargs: Any) -> None:
            if not self._fired:
                self._fired = True
                self.thread.start()
                self.thread.join(timeout=_COMPETITOR_WINDOW_SECONDS)
                self.committed_inside_window = not self.thread.is_alive()
            original(store, *args, **kwargs)

        monkeypatch.setattr(ChunkQueueStore, write, held)

    def finish(self) -> int:
        assert self._fired, "the held request never reached its position write"
        self.thread.join(timeout=10)
        assert not self.thread.is_alive(), "the competitor never finished"
        assert self.status is not None
        return self.status


def test_two_moves_in_one_list_commit_as_some_serial_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Over ``[a, b, c]``, "move c after a" and "move a after c" each read the list, then write.
    Run serially they give ``[c, a, b]`` or ``[b, a, c]``; a move landing a slot computed before
    the other committed gives ``[c, b, a]``, undoing the first move's request."""
    hub = build_hub(tmp_path)
    a, b, c = _ingest_ready(hub, 1), _ingest_ready(hub, 2), _ingest_ready(hub, 3)
    assert hub.client.put("/api/queue", json={"chunk_ids": [a, b, c]}).status_code == 200

    competitor = _Competitor(
        lambda: hub.client.post("/api/queue/position", json={"chunk_id": a, "after_chunk_id": c}).status_code
    )
    competitor.hold(monkeypatch)
    first = hub.client.post("/api/queue/position", json={"chunk_id": c, "after_chunk_id": a})

    assert first.status_code == 200, first.text
    assert competitor.finish() == 200
    assert _ready_order(hub, {"a": a, "b": b, "c": c}) in (["c", "a", "b"], ["b", "a", "c"])
    assert not competitor.committed_inside_window, "the competing move committed inside the first move's unit"


def test_a_promote_after_an_anchor_lands_as_some_serial_order_against_a_move_of_the_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``[a, b, c]`` with no representable slot left between ``a`` and ``b``: promoting ``n`` after
    ``a`` renormalizes the list and lands ``n`` right after ``a``, while "move a after c"
    concurrently sends ``a`` to the tail. Run serially they give ``[n, b, c, a]`` or
    ``[b, c, a, n]``; a renormalization computed before the move committed puts ``a`` back at the
    head, giving ``[a, n, b, c]`` — the move silently undone."""
    hub = build_hub(tmp_path)
    a, b, c = _ingest_ready(hub, 1), _ingest_ready(hub, 2), _ingest_ready(hub, 3)
    n = _ingest_backlog(hub, 4)
    stores = chunk_stores(hub.engine, hub.clock)
    with ranking_unit(hub.engine) as unit:
        stores.queue.record_queue_positions(
            [(a, 1.0), (b, math.nextafter(1.0, math.inf)), (c, 2.0)], at=hub.clock.now(), transaction=unit
        )
    names = {"a": a, "b": b, "c": c, "n": n}
    assert _ready_order(hub, names) == ["a", "b", "c"]

    competitor = _Competitor(
        lambda: hub.client.post("/api/queue/position", json={"chunk_id": a, "after_chunk_id": c}).status_code
    )
    competitor.hold(monkeypatch)
    promoted = hub.client.post(f"/api/chunks/{n}/promote", json={"after_chunk_id": a})

    assert promoted.status_code == 202, promoted.text
    assert competitor.finish() == 200
    assert _ready_order(hub, names) in (["n", "b", "c", "a"], ["b", "c", "a", "n"])
    assert not competitor.committed_inside_window, "the competing move committed inside the promote's unit"


def test_a_promote_after_an_anchor_moved_just_before_its_unit_lands_right_after_the_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over ``[a, b, c]``, "move a after c" commits after the promote's caller resolved its chunk and
    before the promote's unit opens: ``n`` lands right after ``a`` where ``a`` now stands."""
    hub = build_hub(tmp_path)
    a, b, c = _ingest_ready(hub, 1), _ingest_ready(hub, 2), _ingest_ready(hub, 3)
    n = _ingest_backlog(hub, 4)
    assert hub.client.put("/api/queue", json={"chunk_ids": [a, b, c]}).status_code == 200
    original = PromoteService.promote

    def after_the_anchor_moved(service: PromoteService, chunk: Chunk, **kwargs: Any) -> int | None:
        assert _move(hub, "/api/queue/position", a, c) == 200
        return original(service, chunk, **kwargs)

    monkeypatch.setattr(PromoteService, "promote", after_the_anchor_moved)
    promoted = hub.client.post(f"/api/chunks/{n}/promote", json={"after_chunk_id": a})

    assert promoted.status_code == 202, promoted.text
    assert _ready_order(hub, {"a": a, "b": b, "c": c, "n": n}) == ["b", "c", "a", "n"]


def test_a_demote_after_an_anchor_lands_as_some_serial_order_against_a_move_of_the_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backlog mirror of the promote race: backlog ``[p, q, r]`` with no representable slot left
    between ``p`` and ``q``, demoting ``d`` after ``p`` while "move p after r" runs. Run serially they
    give ``[d, q, r, p]`` or ``[q, r, p, d]``; a renormalization computed before the move committed
    gives ``[p, d, q, r]``."""
    hub = build_hub(tmp_path)
    d = _ingest_ready(hub, 1)
    p, q, r = _ingest_backlog(hub, 2), _ingest_backlog(hub, 3), _ingest_backlog(hub, 4)
    stores = chunk_stores(hub.engine, hub.clock)
    with ranking_unit(hub.engine, lock=BACKLOG_RANKING_LOCK) as unit:
        stores.queue.record_backlog_positions(
            [(p, 1.0), (q, math.nextafter(1.0, math.inf)), (r, 2.0)], at=hub.clock.now(), transaction=unit
        )
    names = {"d": d, "p": p, "q": q, "r": r}
    assert _backlog_order(hub, names) == ["p", "q", "r"]

    competitor = _Competitor(lambda: _move(hub, "/api/backlog/position", p, r))
    competitor.hold(monkeypatch, "record_backlog_positions")
    demoted = hub.client.post(f"/api/chunks/{d}/demote", json={"after_chunk_id": p})

    assert demoted.status_code == 202, demoted.text
    assert competitor.finish() == 200
    assert _backlog_order(hub, names) in (["d", "q", "r", "p"], ["q", "r", "p", "d"])
    assert not competitor.committed_inside_window, "the competing move committed inside the demote's unit"


def test_a_whole_order_replace_and_a_move_commit_as_some_serial_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over ``[a, b, c]``, replacing the order with ``c`` first keeps ``a`` before ``b`` as it reads
    them, while "move b to the top" runs. Run serially they give ``[b, c, a]`` or ``[c, b, a]``; a
    replacement computed before the move committed gives ``[c, a, b]``, undoing the move."""
    hub = build_hub(tmp_path)
    a, b, c = _ingest_ready(hub, 1), _ingest_ready(hub, 2), _ingest_ready(hub, 3)
    assert hub.client.put("/api/queue", json={"chunk_ids": [a, b, c]}).status_code == 200

    competitor = _Competitor(lambda: _move(hub, "/api/queue/position", b, None))
    competitor.hold(monkeypatch)
    replaced = hub.client.put("/api/queue", json={"chunk_ids": [c]})

    assert replaced.status_code == 200, replaced.text
    assert competitor.finish() == 200
    assert _ready_order(hub, {"a": a, "b": b, "c": c}) in (["b", "c", "a"], ["c", "b", "a"])
    assert not competitor.committed_inside_window, "the competing move committed inside the replace's unit"


_LISTS = ["/api/queue", "/api/backlog"]


def _gap(hub: HubHarness, path: str, chunk_id: str, after: str | None, before: str | None) -> Any:
    return hub.client.post(
        f"{path}/placement",
        json={"chunk_id": chunk_id, "placement": {"kind": "gap", "after_chunk_id": after, "before_chunk_id": before}},
    )


def _positions(hub: HubHarness, path: str) -> list[tuple[str, int]]:
    resp = hub.client.get(path)
    assert resp.status_code == 200, resp.text
    return [(entry["chunk_id"], entry["position"]) for entry in resp.json()["entries"]]


class _AheadOfThePlacement:
    """Runs ``request`` once, to commit, after the placement's caller resolved its chunks and before its unit opens —
    so the view the placement was asked from is stale by the time it decides — and snapshots ``path``'s positions
    as the competitor left them."""

    def __init__(self, hub: HubHarness, path: str, request: Callable[[], int]) -> None:
        self._hub = hub
        self._path = path
        self._request = request
        self._fired = False
        self.status: int | None = None
        self.positions: list[tuple[str, int]] | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        original = QueueService.place

        def after_the_competitor(service: QueueService, *args: Any, **kwargs: Any) -> RankedOrder:
            if not self._fired:
                self._fired = True
                self.status = self._request()
                self.positions = _positions(self._hub, self._path)
            return original(service, *args, **kwargs)

        monkeypatch.setattr(QueueService, "place", after_the_competitor)


def _abcd(hub: HubHarness, path: str) -> dict[str, str]:
    ingest = _ingest_ready if path == "/api/queue" else _ingest_backlog
    names = {name: ingest(hub, n) for n, name in enumerate("abcd")}
    assert hub.client.put(path, json={"chunk_ids": list(names.values())}).status_code == 200
    return names


def _stale_gap_competitors(hub: HubHarness, path: str, names: dict[str, str]) -> dict[str, Callable[[], int]]:
    """Each competing write that makes the gap between ``a`` and ``b`` of ``path``'s list stale: a reorder into it, a
    chunk entering it from the other list, and its edge ``b`` leaving for the other list."""
    ready = path == "/api/queue"
    spare = _ingest_backlog(hub, 9) if ready else _ingest_ready(hub, 9)
    names["n"] = spare
    enter, leave = ("promote", "demote") if ready else ("demote", "promote")
    return {
        "reorder": lambda: _move(hub, f"{path}/position", names["c"], names["a"]),
        "enter": lambda: (
            hub.client.post(f"/api/chunks/{spare}/{enter}", json={"after_chunk_id": names["a"]}).status_code
        ),
        "leave": lambda: hub.client.post(f"/api/chunks/{names['b']}/{leave}", json={}).status_code,
    }


@pytest.mark.parametrize("path", _LISTS)
@pytest.mark.parametrize("competing", ["reorder", "enter", "leave"])
def test_a_gap_made_stale_before_its_unit_is_refused_and_nothing_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, competing: str
) -> None:
    """Over ``[a, b, c, d]`` the caller asks for ``d`` in the gap between ``a`` and ``b``; the competing write commits
    first. The placement decides on the list it locked, finds ``a`` and ``b`` no longer neighbours (or ``b`` gone
    from the list), refuses with a ``409`` and writes nothing."""
    hub = build_hub(tmp_path)
    names = _abcd(hub, path)
    competitor = _AheadOfThePlacement(hub, path, _stale_gap_competitors(hub, path, names)[competing])
    competitor.install(monkeypatch)

    placed = _gap(hub, path, names["d"], names["a"], names["b"])

    assert competitor.status == (200 if competing == "reorder" else 202)
    assert placed.status_code == 409, placed.text
    refusal = "not-in-list" if competing == "leave" else "placement-gap-not-adjacent"
    assert placed.json()["type"] == f"urn:blizzard:problem:{refusal}"
    assert placed.json()["status"] == 409
    assert _positions(hub, path) == competitor.positions, "the refused placement wrote"


@pytest.mark.parametrize("path", _LISTS)
@pytest.mark.parametrize("competing", ["reorder", "enter", "leave"])
def test_a_competitor_waits_out_a_gap_placements_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, competing: str
) -> None:
    """Over ``[a, b, c, d]``, ``d`` placed in the gap between ``a`` and ``b`` is held at its write while each competing
    write runs. The competitor cannot commit inside the placement's unit, so the placement lands on the order it
    decided from and the competitor applies after it."""
    hub = build_hub(tmp_path)
    names = _abcd(hub, path)
    competitor = _Competitor(_stale_gap_competitors(hub, path, names)[competing])
    competitor.hold(monkeypatch, "record_queue_positions" if path == "/api/queue" else "record_backlog_positions")
    placed = _gap(hub, path, names["d"], names["a"], names["b"])

    assert placed.status_code == 200, placed.text
    assert _ids_of(placed.json()) == [names[n] for n in "adbc"]
    assert competitor.finish() == (200 if competing == "reorder" else 202)
    assert not competitor.committed_inside_window, "the competing write committed inside the placement's unit"
    expected = {"reorder": "acdb", "enter": "andbc", "leave": "adc"}[competing]
    assert _order(hub, path, names) == list(expected)


def _ids_of(body: dict[str, Any]) -> list[str]:
    return [entry["chunk_id"] for entry in body["entries"]]
