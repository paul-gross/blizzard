"""The Python commands that act on a stored hub sign-in, in a session the fleet launched on a machine someone signed in
on: neither ``winter-fleet runner init`` nor ``blizzard hub`` sends a real hub the sign-in or the session's token."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest
from click.testing import CliRunner, Result

from tests.support.scaffolding import HubHarness, build_hub
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.operator_sessions.internal.session_file import SessionFile

_HUB_URL = "http://testserver"
_SIGN_IN = "Bearer stored-sign-in"


class _Machine:
    """The root command as installed, its real session file holding a sign-in and its hub calls routed into ``hub``."""

    def __init__(self, hub: HubHarness) -> None:
        SessionFile.of().save(_HUB_URL, _SIGN_IN.removeprefix("Bearer "))
        #: Each call as its path and the credential it carried.
        self.sent: list[tuple[str, str | None]] = []

        def route(request: httpx2.Request) -> httpx2.Response:
            self.sent.append((request.url.path, request.headers.get("Authorization")))
            answer = hub.client.request(
                request.method, str(request.url), headers=dict(request.headers), content=request.read()
            )
            return httpx2.Response(answer.status_code, content=answer.content, headers=dict(answer.headers))

        def client(
            *,
            base_url: str = "",
            timeout: float | None = None,
            headers: Mapping[str, str] | None = None,
            uds: str | None = None,
        ) -> httpx2.Client:
            del timeout, uds
            return httpx2.Client(transport=httpx2.MockTransport(route), base_url=base_url, headers=headers)

        self._collaborators = replace(CliCollaborators.production(), client_factory=client)

    def run(self, *args: str) -> Result:
        self.sent.clear()
        return CliRunner().invoke(blizzard, args, obj=self._collaborators)


@pytest.fixture
def machine(tmp_path: Path) -> _Machine:
    return _Machine(build_hub(tmp_path))


def _enter_fleet_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WR_FLEET", "1")
    monkeypatch.setenv("WH_TOKEN", "session-token")


@pytest.mark.parametrize(("fleet", "credential"), [(False, _SIGN_IN), (True, None)], ids=["person", "fleet"])
def test_runner_init_sends_the_sign_in_only_outside_a_fleet_session(
    fleet: bool, credential: str | None, machine: _Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if fleet:
        _enter_fleet_session(monkeypatch)

    result = machine.run("runner", "init", str(tmp_path / "runner"), "--hub", _HUB_URL)

    assert result.exit_code == 0, result.output
    assert [sent for path, sent in machine.sent if path == "/api/hosts"] == [credential]
    if fleet:
        assert not {_SIGN_IN, "Bearer session-token"} & {sent for _, sent in machine.sent}


def test_a_hub_command_sends_the_sign_in_only_outside_a_fleet_session(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def list_runners() -> list[tuple[str, str | None]]:
        result = machine.run("hub", "runner", "list", "--hub-url", _HUB_URL)
        assert result.exit_code == 0, result.output
        return list(machine.sent)

    assert list_runners() == [("/api/runners", _SIGN_IN)]

    _enter_fleet_session(monkeypatch)
    assert list_runners() == [("/api/runners", None)]


@pytest.mark.parametrize("command", [("login", "--paste"), ("login", "--no-browser"), ("logout",)], ids=" ".join)
def test_a_fleet_session_can_neither_sign_in_nor_out_and_calls_no_hub(
    command: tuple[str, ...], machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = SessionFile.of().path
    before = stored.read_bytes()
    _enter_fleet_session(monkeypatch)

    result = machine.run("hub", *command, "--hub-url", _HUB_URL)

    assert result.exit_code == 1
    assert "Error: a fleet session cannot sign in or out of a hub" in result.output
    assert "/api/auth/authorize" not in result.output
    assert machine.sent == []
    assert stored.read_bytes() == before
