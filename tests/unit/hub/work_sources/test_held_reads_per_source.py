"""Each source's reads are held for that source's own hold, over a recording adapter and a clock the tests move."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryTrace
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.chunk.status_marker import WorkStatusMarker
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.forges import ForgeId
from winter_fleet.hub.domain.config.work_sources import (
    DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS,
    WorkSourceDraft,
    WorkSourceFields,
)
from winter_fleet.hub.work_sources.held_reads import HeldReads
from winter_fleet.hub.work_sources.source import WorkItem, WorkSourceError

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class _Adapter:
    """Answers every pointer with its current ``title``, counting the reads that reach it."""

    def __init__(self, title: str = "t") -> None:
        self.title = title
        self.reads = 0

    def fetch_many(
        self, pointers: Sequence[WorkRef], *, include_comments: bool
    ) -> Mapping[WorkRef, WorkItem | WorkSourceError]:
        self.reads += 1
        return {pointer: WorkItem(body="b", title=self.title) for pointer in pointers}

    def fetch(self, pointer: WorkRef) -> WorkItem:
        raise AssertionError("a held binding reads through fetch_many")

    def parse(self, token: str) -> WorkRef | None:
        return None

    def label(self, pointer: WorkRef) -> str | None:
        return pointer.ref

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


def _fields(held_for_seconds: int | None = None) -> WorkSourceFields:
    draft = WorkSourceDraft(provider="github", locator="acme/widget", annotate=False, held_for_seconds=held_for_seconds)
    return draft.on(ForgeId("frg_a"), credential_id=CredentialId("cred_a"))


def test_a_read_inside_the_configured_hold_is_served_from_it_and_one_after_it_fetches() -> None:
    clock = FixedClock(_NOW)
    adapter = _Adapter("first")
    binding = HeldReads(clock).binding(adapter, "src", _fields(60).held_for)
    pointer = WorkRef(source="src", ref="1")
    binding.fetch(pointer)
    adapter.title = "second"

    clock.advance(timedelta(seconds=59))
    assert binding.fetch(pointer).title == "first"
    assert adapter.reads == 1

    clock.advance(timedelta(seconds=1))
    assert binding.fetch(pointer).title == "second"
    assert adapter.reads == 2


def test_a_hold_of_zero_holds_nothing() -> None:
    adapter = _Adapter()
    binding = HeldReads(FixedClock(_NOW)).binding(adapter, "src", _fields(0).held_for)
    pointer = WorkRef(source="src", ref="1")

    binding.fetch(pointer)
    binding.fetch(pointer)

    assert adapter.reads == 2


def test_each_source_expires_its_entries_by_its_own_hold_and_an_unset_one_by_the_default() -> None:
    clock = FixedClock(_NOW)
    hold = HeldReads(clock)
    short, unset = _Adapter(), _Adapter()
    configured = _fields(30)
    default = _fields()
    assert default.held_for_seconds is None
    short_binding = hold.binding(short, "short", configured.held_for)
    unset_binding = hold.binding(unset, "unset", default.held_for)
    short_pointer, unset_pointer = WorkRef(source="short", ref="1"), WorkRef(source="unset", ref="1")
    short_binding.fetch(short_pointer)
    unset_binding.fetch(unset_pointer)

    clock.advance(timedelta(seconds=30))
    short_binding.fetch(short_pointer)
    unset_binding.fetch(unset_pointer)
    assert (short.reads, unset.reads) == (2, 1)

    clock.advance(timedelta(seconds=DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS - 30))
    unset_binding.fetch(unset_pointer)
    assert unset.reads == 2
