"""Announcing flow facts: one ``flow-changed`` frame per fact a committed write reports."""

from __future__ import annotations

from collections.abc import Iterable

from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.delivery.ports.flows import IFlowChangePublisher


class FlowAnnouncer:
    """One tenant's flow facts, each announced to the project of the chunk it is about."""

    def __init__(self, publisher: IFlowChangePublisher, records: IReadChunkRecordRepository) -> None:
        self._publisher = publisher
        self._records = records

    def announce(self, written: Iterable[FlowFactWritten]) -> None:
        """Publish one ``flow-changed`` frame per fact in ``written``, in write order. Called only once the write that
        appended them has committed, never under its lock."""
        facts = list(written)
        projects = self._records.projects_of({fact.chunk_id for fact in facts})
        for fact in facts:
            self._publisher.publish_flow_changed(
                fact.flow_id,
                kind=fact.kind,
                submission_id=fact.submission_id,
                chunk_id=fact.chunk_id,
                project_id=projects.get(fact.chunk_id),
                outcome=fact.outcome,
            )
