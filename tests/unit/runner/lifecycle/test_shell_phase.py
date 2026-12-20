"""No agent process identity is required to retain an unfinished shell lease."""

from datetime import UTC, datetime

import pytest

from tests.support.liveness_cutoffs import HUNG_AFTER
from winter_fleet.runner.leases.activity import LeaseActivity
from winter_fleet.runner.leases.model import Lease, shell_phase
from winter_fleet.runner.lifecycle.model import ReapMove, reap_move


@pytest.mark.parametrize("event", ["waiting", "admitted", "running", "submitted", "denied", "route_ended"])
def test_shell_journal_takes_precedence_over_agent_liveness(event: str) -> None:
    lease = Lease("l", "c", "g", "n", "checks", 1, 0, datetime(2026, 1, 1, tzinfo=UTC))
    events = {"waiting", event}
    phase = shell_phase(events, pending=False, closed=False)
    assert phase == event
    assert reap_move(
        lease, taken_over=False, parked=False, alive=False, stale=True, braked=False, shell_phase=phase
    ) == (ReapMove.SHELL_RECOVERY if event == "running" else ReapMove.SKIP)
    assert shell_phase(events, pending=True, closed=False) == "submitted"
    assert shell_phase(events, pending=True, closed=True) == "closed"
    if phase == "running":
        assert (
            LeaseActivity(
                lease, parked=False, alive=False, stale=False, shell_phase=phase, stale_after=HUNG_AFTER
            ).state
            == "running"
        )
