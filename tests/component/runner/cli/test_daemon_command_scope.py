"""Daemon-client command scopes reach the host through the carrier's seams and close as the command ends."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import click
import httpx2
import pytest

from tests.support.worker_http import Bound, bind_transport
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.clock import ManualMonotonicClock
from winter_fleet.foundation.registry.interface import Lifetime, Registry
from winter_fleet.runner.cli import runner
from winter_fleet.runner.cli.children import RunnerCliCollaborators
from winter_fleet.runner.cli.daemon import DaemonDoor
from winter_fleet.runner.cli.daemon_command import ContainerDaemonCommand
from winter_fleet.runner.cli.takeover import ContainerTakeoverCommand
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.child_processes import IChildProcesses, ShellCommand
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses

_URL = ["--runner-url", "http://host"]
_RUNNERS: list[dict[str, object]] = [
    {"runner_id": "rn_a", "name": "alpha", "state": "serving", "served": True, "halted_reasons": []}
]


class _Launcher(SubprocessChildProcesses):
    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.closed = False

    def run_foreground(self, command: ShellCommand, *, cwd: Path | str, env: ChildEnv) -> int:
        self.scripts.append(command.script)
        return 0

    def close(self) -> None:
        self.closed = True


class _RecordingClock(ManualMonotonicClock):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    def monotonic(self) -> float:
        self.reads += 1
        return super().monotonic()


class _Resource:
    pass


def _host(calls: list[str]) -> Bound:
    def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/host/runners":
            return httpx2.Response(200, json={"items": _RUNNERS})
        calls.append(f"{request.method} {path}")
        if path.endswith("/requeues"):
            return httpx2.Response(409, json={"detail": "chunk is not needs_human"})
        if path.endswith("/takeovers"):
            return httpx2.Response(200, json={"takeover_id": "tk_1", "command": "resume", "workdir": "/"})
        return httpx2.Response(200, json={})

    return bind_transport(answer)


def _runner_carrier(bound: Bound, launcher: IChildProcesses) -> RunnerCliCollaborators:
    from winter_fleet.runner.harness.opencode.compatibility.wiring import loopback_transport
    from winter_fleet.runner.harness.opencode_v2.transport_wiring import service_transport

    shared = bound.collaborators
    return RunnerCliCollaborators(
        client_factory=shared.client_factory,
        clock=shared.clock,
        wall_clock=shared.wall_clock,
        monotonic_clock=shared.monotonic_clock,
        children=launcher,
        loopback=loopback_transport(),
        service=service_transport(),
    )


def test_takeover_uses_the_carriers_client_factory_and_launcher_and_closes_neither_seam() -> None:
    calls: list[str] = []
    bound = _host(calls)
    launcher = _Launcher()

    result = bound.runner.invoke(runner, ["takeover", "ch_1", *_URL], obj=_runner_carrier(bound, launcher))

    assert result.exit_code == 0, result.output
    assert launcher.scripts == ["resume"]
    assert calls == [
        "POST /runners/rn_a/api/chunks/ch_1/takeovers",
        "PATCH /runners/rn_a/api/chunks/ch_1/takeovers/tk_1",
    ]
    assert [client.is_closed for client in bound.built] == [True]
    assert not launcher.closed


def test_a_refusal_reaches_the_verb_through_the_carriers_client_which_is_closed() -> None:
    bound = _host([])

    result = bound.runner.invoke(runner, ["requeue", "ch_1", *_URL])

    assert result.exit_code == 1, result.output
    assert "requeue: chunk is not needs_human" in result.output
    assert [client.is_closed for client in bound.built] == [True]


def test_a_shared_carrier_alone_builds_the_production_launcher_over_its_monotonic_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound = _host([])
    clock = _RecordingClock()
    shared = bound.collaborators
    carrier = CliCollaborators(
        client_factory=shared.client_factory, clock=shared.clock, wall_clock=shared.wall_clock, monotonic_clock=clock
    )
    resolved: list[IChildProcesses] = []

    @click.command(cls=ContainerTakeoverCommand, collaborators={"children": IChildProcesses})
    def probe(directory: str, runner_url: str | None, runner: str | None, children: IChildProcesses) -> None:
        resolved.append(children)
        children.run(ShellCommand("true"), cwd=None, env=ChildEnv.operator_shell({}), timeout=30.0)

    monkeypatch.setitem(runner.commands, "probe", probe)
    result = bound.runner.invoke(runner, ["probe", *_URL], obj=carrier)

    assert result.exit_code == 0, result.output
    assert type(resolved[0]) is SubprocessChildProcesses
    assert clock.reads > 0


@pytest.mark.parametrize("ending", ["success", "refusal", "unreachable"])
def test_the_command_container_closes_however_the_command_ends(ending: str, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if ending == "unreachable":
            raise httpx2.ConnectError("nobody home", request=request)
        return httpx2.Response(200, json={"items": _RUNNERS})

    bound = bind_transport(answer)

    def open_resource() -> Iterator[_Resource]:
        events.append("open")
        try:
            yield _Resource()
        finally:
            events.append("close")

    def area(registry: Registry) -> None:
        registry.resource(open_resource, lifetime=Lifetime.COMMAND)

    @click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor, "resource": _Resource}, area=area)
    def probe(
        directory: str, runner_url: str | None, runner: str | None, door: DaemonDoor, resource: _Resource
    ) -> None:
        with door("probe") as daemon:
            daemon.get_from_host("/api/host/runners")
            events.append("invoke")
            if ending == "refusal":
                raise click.ClickException("probe: refused")

    monkeypatch.setitem(runner.commands, "probe", probe)
    result = bound.runner.invoke(runner, ["probe", *_URL])

    assert result.exit_code == (0 if ending == "success" else 1), result.output
    if ending == "unreachable":
        assert "probe: could not reach the runner at http://host" in result.output
    assert events[0] == "open" and events[-1] == "close"
    assert [client.is_closed for client in bound.built] == [True]


def test_a_command_declaring_no_options_reaches_the_target_the_family_declares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound = _host([])
    reached: list[str] = []

    @click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
    def probe(door: DaemonDoor, **target: str | None) -> None:
        with door("probe") as daemon:
            reached.append(daemon.runner_id())

    monkeypatch.setitem(runner.commands, "probe", probe)
    result = bound.runner.invoke(runner, ["probe", *_URL, "--runner", "alpha"])

    assert result.exit_code == 0, result.output
    assert reached == ["rn_a"]


def test_a_command_without_runner_refuses_it(monkeypatch: pytest.MonkeyPatch) -> None:
    @click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor}, runner=False)
    def probe(door: DaemonDoor, **target: str | None) -> None:
        raise AssertionError("not reached")

    monkeypatch.setitem(runner.commands, "probe", probe)
    result = _host([]).runner.invoke(runner, ["probe", *_URL, "--runner", "alpha"])

    assert result.exit_code == 2
    assert "No such option '--runner'" in result.output
