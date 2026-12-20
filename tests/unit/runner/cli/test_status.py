"""``blizzard runner status`` — the machine-local view's pure renderers and daemon-not-running report."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from tests.support.runner_cli_home import (
    init_runner_home,
)
from winter_fleet.foundation.gate_enforceability import UnenforceableGateReason
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.control import (
    _gates_line,  # pyright: ignore[reportPrivateUsage]  # the gates-line renderer has no public surface
    _miss_reason_text,  # pyright: ignore[reportPrivateUsage]
    gate_decision_lines,
)
from winter_fleet.runner.cli.status_view import Unavailable
from winter_fleet.wire.decision import DecisionView
from winter_fleet.wire.runner import UnenforceableGateView


def test_status_reports_a_daemon_that_is_not_running(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)  # initialized, but nothing is serving
    result = CliRunner().invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code != 0
    assert "no runner daemon is serving" in result.output


def test_the_gates_line_annotates_each_gate_the_hub_flagged() -> None:
    flags = [UnenforceableGateView(node="deliver", reason=UnenforceableGateReason.HUB_EXECUTED)]

    assert _gates_line(["build", "deliver"], flags) == "build, deliver (not enforceable: hub-executed)"


def test_the_gates_line_is_plain_until_a_hub_that_flags_has_answered() -> None:
    assert _gates_line(["build", "deliver"], None) == "build, deliver"
    assert _gates_line([], []) == "none"


def test_the_gate_decisions_section_lists_each_open_decision() -> None:
    decisions = [
        DecisionView(
            decision_id="d1",
            chunk_id="ch_1",
            node_id="n1",
            node_name="build",
            epoch=1,
            submitted_at="2026-07-16T12:00:00Z",
        )
    ]

    assert gate_decision_lines(decisions) == [
        "",
        "gate decisions (1):",
        "  chunk=ch_1  node=build  parked at 2026-07-16T12:00:00Z",
    ]


def test_the_gate_decisions_section_counts_none() -> None:
    assert gate_decision_lines([]) == ["", "gate decisions (0):"]


def test_the_gate_decisions_section_is_one_line_when_the_read_was_refused() -> None:
    refused = Unavailable(state="unavailable", status=503, type=None, message=None)
    assert gate_decision_lines(refused) == ["", "gate decisions: unavailable — HTTP 503"]


def test_the_gate_decisions_section_names_a_typed_refusal_in_its_own_words() -> None:
    refused = Unavailable(
        state="unavailable", status=403, type="urn:blizzard:problem:forbidden", message="not your runner"
    )
    assert gate_decision_lines(refused) == [
        "",
        "gate decisions: unavailable — not your runner (urn:blizzard:problem:forbidden)",
    ]


def test_miss_reason_preserves_unknown_and_unrecognized_raw_values() -> None:
    assert _miss_reason_text(None) == "None"
    assert _miss_reason_text(Unrecognized("")) == ""
    assert _miss_reason_text(Unrecognized("future")) == "future"
    assert _miss_reason_text(next(iter(SampleMissReason))) != ""
