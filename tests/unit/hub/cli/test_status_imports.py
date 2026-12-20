"""What ``blizzard hub status`` loads, in a fresh interpreter: its own command graph and nothing of its siblings'."""

from __future__ import annotations

from tests.support.loaded_modules import DAEMON_STACKS, loaded_after_running, within

#: Nothing listens here, so each verb fails at its first request, having loaded everything it needs.
_NOWHERE = ["--hub-url", "http://127.0.0.1:1"]

_STATUS_CLI_MODULES = {
    "winter_fleet.hub.cli",
    "winter_fleet.hub.cli.collaborators",
    "winter_fleet.hub.cli.command",
    "winter_fleet.hub.cli.context",
    "winter_fleet.hub.cli.project_option",
    "winter_fleet.hub.cli.session_service",
    "winter_fleet.hub.cli.status",
    "winter_fleet.hub.cli.views",
    "winter_fleet.hub.cli.wiring",
}


def test_status_loads_no_daemon_stack_and_no_sibling_command_or_provider() -> None:
    loaded = loaded_after_running(["hub", "status", *_NOWHERE])

    assert within(loaded, DAEMON_STACKS) == []
    assert set(within(loaded, ("winter_fleet.hub.cli",))) == _STATUS_CLI_MODULES
    assert sorted(m for m in loaded if m.startswith("winter_fleet.") and m.endswith(".wiring")) == [
        "winter_fleet.cli.wiring",
        "winter_fleet.hub.cli.wiring",
    ]
