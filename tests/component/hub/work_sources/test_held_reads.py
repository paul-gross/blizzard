"""The hub holds each forge-backed work item it reads for its source's hold, 5 minutes unset (component tier).

A real composition over a migrated store, with the GitHub-shaped double served on a loopback port — its request log
is the forge call counter — and a ``FixedClock`` the tests move. The cases a pass cannot trigger mid-read drive the
hold itself over a recording adapter."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.config_inputs import build_hosted_hub_app, hosted_engine, init_hub
from tests.support.scaffolding import (
    ForgeDouble,
    add_tenant,
    forge_state,
    only_tenant,
    tenant_adapter_of,
)
from tests.support.work_source_registry_ops import (
    _ingest,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.work_source_registry_ops
    create,
    forge,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryTrace
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.chunk.ports.work_sources import WorkAnnotateError, WorkCloseError
from winter_fleet.hub.domain.chunk.status_marker import WorkStatusMarker
from winter_fleet.hub.domain.config.work_sources import DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.tenancy import StoreScope
from winter_fleet.hub.work_sources.held_reads import HeldReads, HeldWorkSource
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry, WorkItem, WorkSourceError

# Re-exported so pytest resolves the shared `forge` fixture here; the tests request it by name.
_FIXTURES = (forge,)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
#: A source setting no hold holds its reads for the default.
_HELD = timedelta(seconds=DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS)


@dataclass(frozen=True)
class _Hub:
    client: TestClient
    app: FastAPI
    clock: FixedClock
    double: ForgeDouble
    source_id: str

    def chunk(self, token: str = "widget:1") -> str:
        minted = _ingest(self.client, token)
        assert minted.status_code == 201, minted.text
        return minted.json()["chunk_id"]

    def bulk(self, chunk_id: str, *, comments: bool = False) -> dict[str, Any]:
        resp = self.client.get("/api/work-items", params={"chunk_id": chunk_id, "include_comments": comments})
        assert resp.status_code == 200, resp.text
        (entry,) = resp.json()["chunks"][chunk_id]
        return entry

    def single(self, chunk_id: str) -> dict[str, Any]:
        resp = self.client.get(f"/api/chunks/{chunk_id}/work-items")
        assert resp.status_code == 200, resp.text
        (entry,) = resp.json()["items"]
        return entry

    def forge_reads(self) -> int:
        return forge_state(self.double)["requests"].count("POST /graphql")

    def issue(self, number: int = 1) -> Any:
        return forge_state(self.double)["issues"][f"acme/widget#{number}"]

    def sources(self) -> IWorkSourceRegistry:
        return tenant_adapter_of(self.app, IWorkSourceRegistry)

    def pointer(self, ref: str = "1") -> WorkRef:
        return WorkRef(source=self.source_id, ref=ref)


@pytest.fixture
def hub(tmp_path: Path, forge: tuple[ForgeDouble, str]) -> Iterator[_Hub]:
    config = init_hub(tmp_path / "hub")
    clock = FixedClock(_NOW)
    app = build_hosted_hub_app(config, clock=clock)
    # Never entered as a context manager: no lifespan, so no background sweep reads or writes beside the test.
    client = TestClient(app)
    double, url = forge
    source_id = create(client, app, url, annotate=True)
    yield _Hub(client, app, clock, double, source_id)
    hosted_engine(app).dispose()


def test_a_second_read_within_the_window_makes_no_forge_call_and_matches_the_first(hub: _Hub) -> None:
    chunk_id = hub.chunk()
    first = hub.bulk(chunk_id)
    hub.issue()["title"] = "edited on the forge"
    hub.clock.advance(_HELD - timedelta(seconds=1))

    assert hub.bulk(chunk_id) == first
    assert first["title"] == "t1"
    assert hub.forge_reads() == 1


def test_a_read_past_the_window_asks_the_forge_again(hub: _Hub) -> None:
    chunk_id = hub.chunk()
    hub.bulk(chunk_id)
    hub.issue()["title"] = "edited on the forge"
    hub.clock.advance(_HELD + timedelta(seconds=1))

    assert hub.bulk(chunk_id)["title"] == "edited on the forge"
    assert hub.forge_reads() == 2


def test_a_batch_asks_the_forge_only_for_the_pointers_it_does_not_hold(hub: _Hub) -> None:
    first, second = hub.chunk("widget:1"), hub.chunk("widget:2")
    hub.bulk(first)
    hub.issue(1)["title"] = "edited on the forge"

    resp = hub.client.get("/api/work-items", params=[("chunk_id", first), ("chunk_id", second)])

    assert resp.status_code == 200, resp.text
    assert [resp.json()["chunks"][c][0]["title"] for c in (first, second)] == ["t1", "t2"]
    assert hub.forge_reads() == 2


def test_a_failure_is_not_held(hub: _Hub) -> None:
    chunk_id = hub.chunk()
    held_back = forge_state(hub.double)["issues"].pop("acme/widget#1")

    assert hub.bulk(chunk_id)["error"] is not None
    forge_state(hub.double)["issues"]["acme/widget#1"] = held_back

    entry = hub.bulk(chunk_id)
    assert (entry["error"], entry["title"]) == (None, "t1")
    assert hub.forge_reads() == 2


def test_a_read_with_comments_is_not_answered_by_one_read_without_them(hub: _Hub) -> None:
    chunk_id = hub.chunk()
    hub.issue()["comments"] = ["first"]
    assert hub.bulk(chunk_id)["comments"] == []

    assert hub.bulk(chunk_id, comments=True)["comments"] == ["first"]
    assert hub.forge_reads() == 2


def test_a_read_without_comments_is_answered_by_one_read_with_them(hub: _Hub) -> None:
    chunk_id = hub.chunk()
    hub.issue()["comments"] = ["first"]
    assert hub.bulk(chunk_id, comments=True)["comments"] == ["first"]

    assert hub.bulk(chunk_id)["comments"] == []
    assert hub.single(chunk_id)["comments"] == ["first"]
    assert hub.forge_reads() == 1


def test_a_fetch_miss_holds_the_comments_a_bulk_read_would(hub: _Hub) -> None:
    chunk_id = hub.chunk()
    comments = [f"c{n}" for n in range(40)]
    hub.issue()["comments"] = comments
    source = hub.sources().get(hub.source_id)
    assert source is not None

    assert source.fetch(hub.pointer()).comments == comments
    assert hub.bulk(chunk_id, comments=True)["comments"] == comments
    assert hub.forge_reads() == 1


def test_a_fetch_raises_its_pointers_own_failure(hub: _Hub) -> None:
    source = hub.sources().get(hub.source_id)
    assert source is not None

    with pytest.raises(WorkSourceError, match="widget#99"):
        source.fetch(hub.pointer("99"))


def _set_status(hub: _Hub) -> None:
    annotator = hub.sources().annotator(hub.source_id)
    assert annotator is not None
    annotator.set_status(hub.pointer(), WorkStatusMarker.IN_PROGRESS)


def _clear_status(hub: _Hub) -> None:
    clearer = hub.sources().label_clearer(hub.source_id)
    assert clearer is not None
    clearer.clear_status(hub.pointer())


def _close(hub: _Hub) -> None:
    closer = hub.sources().closer(hub.source_id)
    assert closer is not None
    closer.close(hub.pointer(), trace=None)


_WRITES: dict[str, Callable[[_Hub], None]] = {"set_status": _set_status, "clear_status": _clear_status, "close": _close}


@pytest.mark.parametrize("write", _WRITES.values(), ids=list(_WRITES))
def test_a_write_drops_both_of_the_pointers_entries(hub: _Hub, write: Callable[[_Hub], None]) -> None:
    chunk_id = hub.chunk()
    hub.bulk(chunk_id)
    hub.bulk(chunk_id, comments=True)
    assert hub.forge_reads() == 2

    write(hub)

    hub.bulk(chunk_id)
    hub.bulk(chunk_id, comments=True)
    assert hub.forge_reads() == 4


@pytest.mark.parametrize("write", _WRITES.values(), ids=list(_WRITES))
def test_a_write_that_raises_drops_the_pointer_too(hub: _Hub, write: Callable[[_Hub], None]) -> None:
    chunk_id = hub.chunk()
    hub.bulk(chunk_id)
    forge_state(hub.double)["forbidden"] = True

    with pytest.raises((WorkAnnotateError, WorkCloseError)):
        write(hub)

    hub.bulk(chunk_id)
    assert hub.forge_reads() == 2


def test_an_edit_that_rebuilds_the_adapter_drops_the_sources_entries(hub: _Hub) -> None:
    chunk_id = hub.chunk()
    hub.bulk(chunk_id)
    assert hub.client.put("/api/secrets/gh/value", json={"value": "tok-b"}).status_code == 200
    hub.issue()["title"] = "read under the new secret"

    assert hub.bulk(chunk_id)["title"] == "read under the new secret"
    assert hub.forge_reads() == 2


def test_the_hub_source_is_never_held(hub: _Hub) -> None:
    minted = hub.client.post("/api/work-sources/hub/items", json={"title": "before", "body": "b"})
    assert minted.status_code == 201, minted.text
    chunk_id, ref = minted.json()["chunk_id"], minted.json()["ref"]
    assert hub.bulk(chunk_id)["title"] == "before"
    edited = hub.client.patch(f"/api/work-sources/hub/items/{ref}", json={"title": "after"})
    assert edited.status_code == 200, edited.text

    assert hub.bulk(chunk_id)["title"] == "after"
    assert not isinstance(hub.sources().get("hub"), HeldWorkSource)


def test_one_tenants_held_entry_never_answers_another(hub: _Hub) -> None:
    mine = only_tenant(hub.app)
    other = add_tenant(hosted_engine(hub.app), "other")
    process = hub.app.state.hub_process
    process.resolver.get(OpenTenants).refresh()
    ours, theirs = _Adapter("ours"), _Adapter("theirs")
    my_hold = process.tenants.resolve(StoreScope(mine), HeldReads)
    their_hold = process.tenants.resolve(StoreScope(other), HeldReads)

    assert my_hold is not their_hold
    assert my_hold.binding(ours, "src", _HELD).fetch(_POINTER).title == "ours"
    assert their_hold.binding(theirs, "src", _HELD).fetch(_POINTER).title == "theirs"
    assert theirs.reads == 1


# --------------------------------------------------------------------------- #
# The hold itself, over a recording adapter: what happens while a read is in flight.


class _Adapter:
    """Answers every pointer with ``title``, running ``during`` inside each read."""

    def __init__(self, title: str = "t") -> None:
        self.title = title
        self.reads = 0
        self.during: Callable[[], object] = lambda: None

    def fetch_many(
        self, pointers: Sequence[WorkRef], *, include_comments: bool
    ) -> Mapping[WorkRef, WorkItem | WorkSourceError]:
        self.reads += 1
        self.during()
        return {pointer: WorkItem(body="b", title=self.title) for pointer in pointers}

    def fetch(self, pointer: WorkRef) -> WorkItem:
        raise AssertionError("a held binding reads through fetch_many")

    def parse(self, token: str) -> WorkRef | None:
        return None

    def label(self, pointer: WorkRef) -> str | None:
        return f"src#{pointer.ref}"

    def web_url(self, pointer: WorkRef, *, live_holder: str | None) -> str | None:
        return None

    def forge_reference(self, pointer: WorkRef) -> str | None:
        return None

    def set_status(self, pointer: WorkRef, marker: WorkStatusMarker) -> None:
        return None

    def clear_status(self, pointer: WorkRef) -> None:
        return None

    def marked_refs(self) -> dict[WorkRef, frozenset[WorkStatusMarker]]:
        return {}

    def close(self, pointer: WorkRef, *, trace: DeliveryTrace | None) -> None:
        return None


_POINTER = WorkRef(source="src", ref="1")


def test_a_read_in_flight_when_its_pointer_is_written_stores_nothing() -> None:
    adapter = _Adapter()
    binding = HeldReads(FixedClock(_NOW)).binding(adapter, "src", _HELD)
    adapter.during = lambda: binding.clear_status(_POINTER)

    binding.fetch(_POINTER)
    adapter.during = lambda: None
    binding.fetch(_POINTER)
    binding.fetch(_POINTER)

    assert adapter.reads == 2


def test_a_read_in_flight_when_its_source_is_rebuilt_stores_nothing() -> None:
    hold = HeldReads(FixedClock(_NOW))
    old, new = _Adapter("old"), _Adapter("new")
    binding = hold.binding(old, "src", _HELD)
    rebuilt: list[HeldWorkSource] = []
    old.during = lambda: rebuilt.append(hold.binding(new, "src", _HELD))

    binding.fetch(_POINTER)

    assert rebuilt[0].fetch(_POINTER).title == "new"
    assert new.reads == 1


def test_a_replaced_binding_neither_stores_nor_is_answered() -> None:
    hold = HeldReads(FixedClock(_NOW))
    old, new = _Adapter("old"), _Adapter("new")
    replaced = hold.binding(old, "src", _HELD)
    current = hold.binding(new, "src", _HELD)

    replaced.fetch(_POINTER)
    assert current.fetch(_POINTER).title == "new"

    assert replaced.fetch(_POINTER).title == "old"
    assert old.reads == 2


def test_a_write_through_a_replaced_binding_drops_the_pointer() -> None:
    hold = HeldReads(FixedClock(_NOW))
    adapter = _Adapter()
    replaced = hold.binding(_Adapter(), "src", _HELD)
    current = hold.binding(adapter, "src", _HELD)
    current.fetch(_POINTER)

    replaced.close(_POINTER, trace=None)
    current.fetch(_POINTER)

    assert adapter.reads == 2
