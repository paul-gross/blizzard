"""The lease-less release and binding-recovery admission rules, pinned by value."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.lifecycle.recovery_admission import (
    incomplete_release_allowed,
    recovery_admissible,
    release_completion_allowed,
    throttled_release_allowed,
)

_LEASE = Lease(
    lease_id="lease_1",
    chunk_id="ch_1",
    graph_id="gr_1",
    node_id="nd_build",
    node_name="build",
    epoch=1,
    retries_max=2,
    created_at=datetime(2026, 7, 1, 12, 0, tzinfo=UTC),
)

_CLEAR = ChunkHoldFacts(
    takeover_open=False,
    recovery_pending=False,
    active_lease=None,
    requeue_pending=False,
    escalation_lease_ids=frozenset(),
    binding_held=True,
    ask_unparked=False,
    shell_quarantined=False,
)

#: One held-up fact at a time, over a chunk nothing else holds.
_HOLDS: dict[str, dict[str, Any]] = {
    "takeover": {"takeover_open": True},
    "recovery": {"recovery_pending": True},
    "live-lease": {"active_lease": _LEASE},
    "requeue": {"requeue_pending": True},
    "escalation": {"escalation_lease_ids": frozenset({"lease_1"})},
    "unbound": {"binding_held": False},
    "unparked-ask": {"ask_unparked": True},
    "quarantine": {"shell_quarantined": True},
}


@pytest.mark.parametrize(
    ("rule", "refused_by"),
    [
        (throttled_release_allowed, {"takeover", "recovery", "live-lease", "requeue", "escalation", "quarantine"}),
        (incomplete_release_allowed, {"takeover", "recovery", "live-lease", "quarantine"}),
        (release_completion_allowed, {"takeover", "live-lease", "requeue", "escalation"}),
    ],
    ids=["throttled", "incomplete-binding", "completion"],
)
def test_each_release_rule_is_refused_by_exactly_its_clauses(
    rule: Callable[[ChunkHoldFacts], bool], refused_by: set[str]
) -> None:
    assert rule(_CLEAR)
    assert {name for name, held in _HOLDS.items() if not rule(replace(_CLEAR, **held))} == refused_by


def test_a_recovery_is_admitted_for_the_unchanged_live_lease() -> None:
    assert recovery_admissible(replace(_CLEAR, active_lease=_LEASE), _LEASE)
    assert recovery_admissible(
        replace(_CLEAR, active_lease=_LEASE, escalation_lease_ids=frozenset({"lease_0"})), _LEASE
    )


@pytest.mark.parametrize(
    "held",
    [
        {"takeover_open": True},
        {"recovery_pending": True},
        {"active_lease": None},
        {"active_lease": replace(_LEASE, epoch=2)},
        {"requeue_pending": True},
        {"ask_unparked": True},
        {"shell_quarantined": True},
    ],
    ids=["takeover", "recovery", "closed", "changed", "requeue", "unparked-ask", "quarantine"],
)
def test_a_recovery_is_refused(held: dict[str, Any]) -> None:
    facts = replace(replace(_CLEAR, active_lease=_LEASE), **held)
    assert not recovery_admissible(facts, _LEASE)
