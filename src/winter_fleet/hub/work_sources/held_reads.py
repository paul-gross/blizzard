"""Holds each forge-backed work item a tenant reads for its source's hold, in memory only.

:meth:`HeldReads.binding` wraps a source's built adapter with the source's hold: its reads answer from the hold first,
and its writes drop the pointer's held entries. Only successful reads are held; a hold of zero holds nothing. The
built-in ``hub`` source is never wrapped."""

from __future__ import annotations

# Guards this process's own held entries, never a store write.
# ast-grep-ignore: bzh:store-exclusive-write
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import adapter_model, collaborator
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryTrace
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.chunk.ports.work_sources import IWorkAnnotator, IWorkCloser
from winter_fleet.hub.domain.chunk.status_marker import WorkStatusMarker
from winter_fleet.hub.work_sources.source import IWorkSource, IWorkSourceBatchReader, WorkItem, WorkSourceError


class IHoldableWorkSource(IWorkSource, IWorkSourceBatchReader, IWorkAnnotator, IWorkCloser, Protocol):
    """A configured source's adapter: every capability the registry hands its binding out as. The batch read is
    required here, since every miss is filled through it so one entry carries one shape."""


#: Holds one in-flight read's answers.
_Keep = Callable[[Mapping[WorkRef, WorkItem | WorkSourceError]], Mapping[WorkRef, WorkItem | WorkSourceError]]


def _read_at(item: WorkItem) -> datetime:
    """A held item's stamp; every entry carries one."""
    assert item.fetched_at is not None
    return item.fetched_at


@adapter_model
@dataclass(frozen=True)
class _Held:
    """One held item, with how long its source holds it."""

    item: WorkItem
    held_for: timedelta

    def expired(self, now: datetime) -> bool:
        return _read_at(self.item) <= now - self.held_for


@collaborator
@dataclass(eq=False)
class _Read:
    """One adapter read in flight, noting the pointers written while it runs."""

    _written: set[WorkRef] = field(default_factory=lambda: set[WorkRef]())

    def note_write(self, pointer: WorkRef) -> None:
        self._written.add(pointer)

    def may_hold(self, pointer: WorkRef) -> bool:
        """Whether ``pointer`` went unwritten while this read ran."""
        return pointer not in self._written


class HeldReads:
    """One tenant's held work items, apart by whether they were read with comments.

    Each :meth:`binding` of a source starts a new generation of it: the source's entries are dropped, and an earlier
    generation's binding is neither answered from the hold nor stored into it."""

    def __init__(self, clock: IClock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[tuple[WorkRef, bool], _Held] = {}
        self._generations: dict[str, int] = {}
        self._holds: dict[str, timedelta] = {}
        self._in_flight: set[_Read] = set()

    def binding(self, adapter: IHoldableWorkSource, source_id: str, held_for: timedelta) -> HeldWorkSource:
        """``adapter``, the source's newest, read through the hold, each read it holds answering for ``held_for``."""
        with self._lock:
            generation = self._generations.get(source_id, 0) + 1
            self._generations[source_id] = generation
            self._holds[source_id] = held_for
            for key in [key for key in self._entries if key[0].source == source_id]:
                del self._entries[key]
        return HeldWorkSource(adapter, self, source_id, generation)

    def held(
        self, source_id: str, generation: int, pointers: Sequence[WorkRef], *, include_comments: bool
    ) -> dict[WorkRef, WorkItem]:
        """The pointers the hold answers. A read with comments is answered only by an entry read with them; one
        without is answered by the newer of either, its comments left empty."""
        with self._lock:
            self._expire()
            if generation != self._generations[source_id]:
                return {}
            found: dict[WorkRef, WorkItem] = {}
            for pointer in pointers:
                flags = (True,) if include_comments else (True, False)
                entries = [entry.item for flag in flags if (entry := self._entries.get((pointer, flag))) is not None]
                if entries:
                    item = max(entries, key=_read_at)
                    found[pointer] = item if include_comments else replace(item, comments=[])
            return found

    @contextmanager
    def reading(self, source_id: str, generation: int, *, include_comments: bool) -> Generator[_Keep]:
        """Around one adapter read: what it yields takes that read's answers, returns them with each item stamped with
        when it was read, and holds those items — never a failure, and nothing for a pointer written, or a source
        rebuilt, since the read began."""
        read = _Read()

        def keep(
            outcomes: Mapping[WorkRef, WorkItem | WorkSourceError],
        ) -> Mapping[WorkRef, WorkItem | WorkSourceError]:
            with self._lock:
                self._expire()
                now = self._clock.now()
                stamped = {
                    pointer: replace(outcome, fetched_at=now) if isinstance(outcome, WorkItem) else outcome
                    for pointer, outcome in outcomes.items()
                }
                held_for = self._holds[source_id]
                if generation == self._generations[source_id] and held_for > timedelta(0):
                    for pointer, outcome in stamped.items():
                        if isinstance(outcome, WorkItem) and read.may_hold(pointer):
                            self._entries[(pointer, include_comments)] = _Held(outcome, held_for)
                return stamped

        with self._lock:
            self._in_flight.add(read)
        try:
            yield keep
        finally:
            with self._lock:
                self._in_flight.discard(read)

    def drop(self, pointer: WorkRef) -> None:
        """Forget ``pointer``'s entries, and whatever a read now in flight answers for it."""
        with self._lock:
            self._expire()
            self._entries.pop((pointer, True), None)
            self._entries.pop((pointer, False), None)
            for read in self._in_flight:
                read.note_write(pointer)

    def _expire(self) -> None:
        """Remove every entry past its own source's hold; the caller holds the lock."""
        now = self._clock.now()
        for key in [key for key, entry in self._entries.items() if entry.expired(now)]:
            del self._entries[key]


class HeldWorkSource:
    """A configured source's adapter behind the hold, presenting the adapter's capabilities."""

    def __init__(self, adapter: IHoldableWorkSource, hold: HeldReads, source_id: str, generation: int) -> None:
        self._adapter = adapter
        self._hold = hold
        self._source_id = source_id
        self._generation = generation

    def parse(self, token: str) -> WorkRef | None:
        return self._adapter.parse(token)

    def fetch(self, pointer: WorkRef) -> WorkItem:
        """The pointer with its comments. A miss reads through the adapter's batch read, never its ``fetch``, so one
        entry holds the same comments whichever read filled it."""
        outcome = self.fetch_many([pointer], include_comments=True).get(pointer)
        if outcome is None:
            raise WorkSourceError(f"{self._adapter.label(pointer)}: the source returned no answer")
        if isinstance(outcome, WorkSourceError):
            raise outcome
        return outcome

    def fetch_many(
        self, pointers: Sequence[WorkRef], *, include_comments: bool
    ) -> Mapping[WorkRef, WorkItem | WorkSourceError]:
        held = self._hold.held(self._source_id, self._generation, pointers, include_comments=include_comments)
        misses = [pointer for pointer in pointers if pointer not in held]
        if not misses:
            return held
        with self._hold.reading(self._source_id, self._generation, include_comments=include_comments) as keep:
            outcomes = keep(self._adapter.fetch_many(misses, include_comments=include_comments))
        return {**held, **outcomes}

    def label(self, pointer: WorkRef) -> str | None:
        return self._adapter.label(pointer)

    def web_url(self, pointer: WorkRef, *, live_holder: str | None) -> str | None:
        return self._adapter.web_url(pointer, live_holder=live_holder)

    def forge_reference(self, pointer: WorkRef) -> str | None:
        return self._adapter.forge_reference(pointer)

    def set_status(self, pointer: WorkRef, marker: WorkStatusMarker) -> None:
        with self._writing(pointer):
            self._adapter.set_status(pointer, marker)

    def clear_status(self, pointer: WorkRef) -> None:
        with self._writing(pointer):
            self._adapter.clear_status(pointer)

    def marked_refs(self) -> dict[WorkRef, frozenset[WorkStatusMarker]]:
        return self._adapter.marked_refs()

    def close(self, pointer: WorkRef, *, trace: DeliveryTrace | None) -> None:
        with self._writing(pointer):
            self._adapter.close(pointer, trace=trace)

    @contextmanager
    def _writing(self, pointer: WorkRef) -> Generator[None]:
        """Drop the pointer once its write ends, whether it succeeded or raised."""
        try:
            yield
        finally:
            self._hold.drop(pointer)


_held_work_source_conforms: type[IHoldableWorkSource] = HeldWorkSource
