"""What a test observes of an outcome's capture: the lock its buffering unit took, and whether each announced fact had
committed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository


@dataclass
class CommittedFacts:
    """A publisher double recording each announced fact's kind, and whether a fresh connection could already see it."""

    outbound: IReadOutboundRepository
    announced: list[tuple[str, bool]] = field(default_factory=list[tuple[str, bool]])

    def publish_fact_changed(self, *, seq: int, kind: str, chunk_id: str | None, lease_id: str | None) -> int:
        self.announced.append((kind, any(fact.seq == seq for fact in self.outbound.pending_outbound())))
        return seq

    @property
    def publisher(self) -> IRunnerEventPublisher:
        return cast(IRunnerEventPublisher, self)


def assert_buffered_under_the_lease_lock(statements: list[tuple[str, Any]], lease_id: str) -> None:
    """The write unit that buffered the outcome opened by updating ``lease_id``'s row, ahead of every read and insert."""
    texts = [statement for statement, _ in statements]
    (insert,) = [i for i, text in enumerate(texts) if text.startswith("INSERT INTO outbound_buffer")]
    begin = max(i for i in range(insert) if texts[i] == "BEGIN IMMEDIATE")
    first, parameters = statements[begin + 1]
    assert first.startswith("UPDATE leases SET lease_id"), first
    assert lease_id in parameters
