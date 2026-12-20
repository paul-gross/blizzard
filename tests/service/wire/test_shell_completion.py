"""Shell evidence, escalation and duplicate deliveries through the mock runner gateway."""

import json

import pytest

from tests.service.wire.shell import drive, seed_shell
from tests.support.mock_fleet import mock_hub, mock_runner, require_mock_fleet, service_gate
from tests.support.scaffolding import url_of
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.runner.hub.node_steps import apply_reply_of
from winter_fleet.wire.envelope import ApplyResponse

pytestmark = [pytest.mark.service, service_gate]


@pytest.mark.parametrize(
    ("target", "expected"), [("done", ApplyOutcome.DONE), ("missing", ApplyOutcome.PARKED_AT_GATE)]
)
def test_report_is_fenced_and_replayable(target: str, expected: ApplyOutcome) -> None:
    bins = require_mock_fleet()
    with mock_hub(bins) as hub, mock_runner(bins, url_of(hub)) as runner:
        chunk = seed_shell(hub, landing=target)
        drive(runner, "register", shell_checks=True)
        assert drive(runner, "claim", chunk_id=chunk, shell_checks=True)["claimed"]
        report = json.dumps({"version": 1, "outcome": "pass", "summary": "No checks run", "results": []})
        artifacts = [{"kind": "asset", "name": "check-report", "content": report, "attached": False}]
        refused = drive(runner, "complete", chunk_id=chunk, choice="fail", artifacts=artifacts)
        assert apply_reply_of(ApplyResponse.model_validate(refused["response"])).outcome is ApplyOutcome.FAILURE
        runner.post("/_levers/replay", json={"chunk_id": chunk}).raise_for_status()
        accepted = drive(runner, "complete", chunk_id=chunk, choice="pass", artifacts=artifacts)
        for delivery in (accepted, accepted["replayed"]):
            assert delivery["status"] == 200
            assert apply_reply_of(ApplyResponse.model_validate(delivery["response"])).outcome is expected
        detail = drive(runner, "get-chunk", chunk_id=chunk)["response"]
        assert (detail["escalation"] is not None) == (expected is ApplyOutcome.PARKED_AT_GATE)
