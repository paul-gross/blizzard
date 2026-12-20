"""Which escalation candidates are open — a pure function over hand-built facts (unit tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from winter_fleet.hub.domain.chunk.model import (
    ChunkFacts,
    EscalationFact,
    LeaseFact,
    RequeueFact,
    RouteCreatedFact,
    RouteReleasedFact,
)
from winter_fleet.hub.domain.chunk.ports.escalations import open_escalations

_T0 = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return _T0 + timedelta(seconds=seconds)


def _escalated() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        leases=[LeaseFact(epoch=1, minted_at=_at(0))],
        routes_created=[RouteCreatedFact(created_at=_at(0))],
        escalations=[
            EscalationFact(
                epoch=1, recorded_at=_at(2), takeover_command="cd a && resume", cause="stuck", detail="d", id=9
            )
        ],
    )


def test_an_open_escalation_carries_its_command_cause_and_detail() -> None:
    (only,) = open_escalations(["ch_a"], {"ch_a": _escalated()})

    assert (only.escalation_id, only.chunk_id, only.recorded_at, only.takeover_command, only.cause, only.detail) == (
        9,
        "ch_a",
        _at(2),
        "cd a && resume",
        "stuck",
        "d",
    )


def test_a_superseded_escalation_and_a_candidate_without_facts_are_not_open() -> None:
    requeued = replace(
        _escalated(),
        promoted=True,
        routes_released=[RouteReleasedFact(released_at=_at(3))],
        requeues=[RequeueFact(requeued_at=_at(3))],
    )

    opens = open_escalations(["ch_gone", "ch_requeued", "ch_open"], {"ch_requeued": requeued, "ch_open": _escalated()})

    assert [e.chunk_id for e in opens] == ["ch_open"]
