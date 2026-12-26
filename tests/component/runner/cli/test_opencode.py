"""``winter-fleet runner opencode compatibility``, ``drive`` and ``attend`` reach the OpenCode 2 service through the
carrier's transport: a fake handed in as ``obj`` is the one every command talks to, with no socket opened."""

from __future__ import annotations

import json
import signal
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
from click.testing import CliRunner

from tests.support.opencode_v2_session_service import (
    REGISTRATION,
    Record,
    SessionService,
    SessionTransport,
    assistant,
    idle,
    tool,
)
from tests.support.worker_http import bind_local_only, bind_transport
from winter_fleet.foundation.clock import ManualMonotonicClock, SystemMonotonicClock
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.children import RunnerCliCollaborators
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.opencode_v2.attend import DEFAULT_STOP_SECONDS
from winter_fleet.runner.harness.opencode_v2.drive import DEFAULT_GRACE_SECONDS
from winter_fleet.runner.harness.opencode_v2.request import METADATA_KEY, DriveKind, DriveRequest, write_request
from winter_fleet.runner.harness.opencode_v2.result import Outcome, parse_result
from winter_fleet.runner.harness.opencode_v2.transport import (
    IServiceTransport,
    ServiceRequest,
    ServiceResponse,
    ServiceUnreachableError,
    UrllibServiceTransport,
)
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.child_processes import ChildRun
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses


class _RefusingService:
    """A service transport that records each request and refuses the connection."""

    def __init__(self) -> None:
        self.requests: list[ServiceRequest] = []

    def send(self, request: ServiceRequest) -> ServiceResponse:
        self.requests.append(request)
        raise ServiceUnreachableError("the fake service answers nobody")

    def stream(self, request: ServiceRequest) -> AbstractContextManager[Iterator[bytes]]:
        self.requests.append(request)
        raise ServiceUnreachableError("the fake service answers nobody")


class _VersionOnly(SubprocessChildProcesses):
    """Answers every ``run`` as a successful OpenCode 2.1.4, launching nothing."""

    def run(self, command: Any, *, cwd: Path | str | None, env: ChildEnv, timeout: float, **kwargs: Any) -> ChildRun:
        del command, cwd, env, timeout, kwargs
        return ChildRun(exit_code=0, stdout="2.1.4\n", stderr="", timed_out=False)


def _carrier(service: IServiceTransport, **replacements: Any) -> RunnerCliCollaborators:
    return replace(RunnerCliCollaborators.extending(bind_local_only().collaborators), service=service, **replacements)


def _register(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    path = home / ".local" / "state" / "opencode" / "service.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"id": "svc_1", "version": "2.1.4", "url": "http://127.0.0.1:9", "pid": 1, "password": "pw"})
    )


def test_the_production_carrier_holds_the_urllib_service_transport() -> None:
    carrier = RunnerCliCollaborators.extending(bind_local_only().collaborators)
    assert isinstance(carrier.service, UrllibServiceTransport)


def test_drive_talks_to_the_carriers_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _register(tmp_path, monkeypatch)
    fake = _RefusingService()
    request = DriveRequest(
        kind=DriveKind.SPAWN,
        session_id="ses_1",
        directory=str(tmp_path),
        prompt="p",
        runner_id="run_1",
        lease_id="lease_1",
        autonomy=Autonomy.Normal,
    )
    path = write_request(tmp_path / "requests", request)

    answer = CliRunner().invoke(runner_group, ["opencode", "drive", "--request", str(path)], obj=_carrier(fake))

    assert answer.exit_code == 0, answer.output
    result = parse_result(answer.output)
    assert result is not None and result.outcome is Outcome.FAILED
    assert len(fake.requests) == 1 and fake.requests[0].url.startswith("http://127.0.0.1:9")


def test_attend_talks_to_the_carriers_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _register(tmp_path, monkeypatch)
    fake = _RefusingService()
    opened: list[object] = []

    def execvp(file: str, argv: list[str]) -> None:
        del file
        opened.append(argv)

    monkeypatch.setattr("os.execvp", execvp)

    answer = CliRunner().invoke(runner_group, ["opencode", "attend", "ses_1"], obj=_carrier(fake))

    assert answer.exit_code != 0
    assert "no OpenCode service holds the session" in answer.output
    assert len(fake.requests) == 1 and opened == []


def test_the_opencode_two_compatibility_proof_talks_to_the_carriers_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(tmp_path, monkeypatch)
    fake = _RefusingService()
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    evidence = tmp_path / "evidence"
    argv: Sequence[str] = [
        "opencode",
        "compatibility",
        "--binary",
        str(binary),
        "--evidence-dir",
        str(evidence),
        "--model",
        "p/m",
        "--variant",
        "high",
        "--allow-live-provider",
    ]

    answer = CliRunner().invoke(
        runner_group, list(argv), obj=_carrier(fake, children=_VersionOnly(SystemMonotonicClock()))
    )

    assert fake.requests, answer.output
    assert answer.exit_code == 1, answer.output


class _Reached(Exception):
    """Raised by :class:`_TrippingClock` the first time anything reads it."""


class _TrippingClock(ManualMonotonicClock):
    """A manual clock whose first reading proves the command handed it on, by ending the command there."""

    def monotonic(self) -> float:
        raise _Reached


@pytest.fixture
def sigint() -> Iterator[None]:
    """Restores the SIGINT handler ``drive`` installs."""
    previous = signal.getsignal(signal.SIGINT)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def _register_service(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    path = home / ".local" / "state" / "opencode" / "service.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(asdict(REGISTRATION)))


class _RemovingTransport(SessionTransport):
    """Answers like the service, and removes a session on ``DELETE``, which the proof's cleanup asks for."""

    def send(self, request: ServiceRequest) -> ServiceResponse:
        if request.method == "DELETE" and self.service is not None:
            self.requests.append(request)
            self.service.sessions.pop(urlsplit(request.url).path.rsplit("/", 1)[1], None)
            return ServiceResponse(204, b"")
        return super().send(request)


def _keeps_running(service: SessionService, session_id: str, body: Record) -> None:
    del body
    service.running.add(session_id)


@pytest.mark.usefixtures("sigint")
def test_drive_measures_its_interrupt_grace_on_the_carriers_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register_service(tmp_path, monkeypatch)
    service = SessionService(on_prompt=_keeps_running)
    service.failing["/interrupt"] = 200

    def interrupt_once_prompted(answering: SessionService) -> None:
        if answering.prompts and answering.running:
            answering.on_poll = None
            signal.raise_signal(signal.SIGINT)

    service.on_poll = interrupt_once_prompted
    clock = ManualMonotonicClock()
    request = DriveRequest(
        kind=DriveKind.SPAWN,
        session_id="ses_1",
        directory=str(tmp_path),
        prompt="p",
        runner_id="run_1",
        lease_id="lease_1",
        autonomy=Autonomy.Normal,
    )
    path = write_request(tmp_path / "requests", request)

    answer = CliRunner().invoke(
        runner_group,
        ["opencode", "drive", "--request", str(path)],
        obj=_carrier(SessionTransport(service), monotonic_clock=clock),
    )

    assert answer.exit_code == 0, answer.output
    result = parse_result(answer.output)
    assert result is not None and result.outcome is Outcome.INTERRUPTED
    assert clock.delays and set(clock.delays) == {0.2}
    assert clock.reading >= DEFAULT_GRACE_SECONDS > clock.reading - clock.delays[-1]


def _finishes_after_a_tool(service: SessionService, session_id: str, body: Record) -> None:
    del body
    service.messages[session_id] += [assistant("msg_a", "done", tools=(tool("call_1"),)), idle("msg_i")]


@pytest.mark.usefixtures("sigint")
def test_drive_heartbeats_over_the_carriers_http_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _register_service(tmp_path, monkeypatch)
    monkeypatch.setenv("BLIZZARD_RUNNER_URL", "http://runner.test")
    monkeypatch.setenv("BLIZZARD_LEASE_ID", "lease_1")
    monkeypatch.setenv("BLIZZARD_LEASE_TOKEN", "token_1")
    monkeypatch.delenv("BLIZZARD_TRACEPARENT", raising=False)
    received: list[httpx2.Request] = []

    def runner_api(sent: httpx2.Request) -> httpx2.Response:
        received.append(sent)
        return httpx2.Response(204)

    service = SessionTransport(SessionService(on_prompt=_finishes_after_a_tool))
    carrier = replace(RunnerCliCollaborators.extending(bind_transport(runner_api).collaborators), service=service)
    request = DriveRequest(
        kind=DriveKind.SPAWN,
        session_id="ses_1",
        directory=str(tmp_path),
        prompt="p",
        runner_id="run_1",
        lease_id="lease_1",
        autonomy=Autonomy.Normal,
    )
    path = write_request(tmp_path / "requests", request)

    answer = CliRunner().invoke(runner_group, ["opencode", "drive", "--request", str(path)], obj=carrier)

    assert answer.exit_code == 0, answer.output
    assert [(sent.url.path, json.loads(sent.content), sent.headers["X-Winter-Lease-Token"]) for sent in received] == [
        ("/api/heartbeat", {"lease_id": "lease_1"}, "token_1")
    ]


def test_attend_measures_its_stop_grace_on_the_carriers_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _register_service(tmp_path, monkeypatch)
    service = SessionService()
    service.add_session("ses_1", metadata={METADATA_KEY: {"runner": "run_1", "lease": "lease_1"}})
    service.running.add("ses_1")
    service.failing["/interrupt"] = 200
    opened: list[list[str]] = []

    def execvp(file: str, argv: list[str]) -> None:
        del file
        opened.append(argv)

    monkeypatch.setattr("os.execvp", execvp)
    clock = ManualMonotonicClock()

    answer = CliRunner().invoke(
        runner_group,
        ["opencode", "attend", "ses_1"],
        obj=_carrier(SessionTransport(service), monotonic_clock=clock),
    )

    assert answer.exit_code == 0, answer.output
    assert "still runs" in answer.output
    assert clock.delays and set(clock.delays) == {0.2}
    assert clock.reading >= DEFAULT_STOP_SECONDS > clock.reading - clock.delays[-1]
    assert service.sessions["ses_1"]["permissions"] == [] and len(opened) == 1


def _runs_a_new_child(service: SessionService, session_id: str, body: Record) -> None:
    service.add_session("ses_new", parent=session_id)
    service.messages["ses_new"] = [assistant("msg_c", "child"), idle("msg_ci")]
    service.messages[session_id] += [assistant("msg_a", "root"), idle("msg_i")]


@pytest.mark.parametrize("marked", [False, True])
def test_a_turn_covers_its_children_and_a_takeover_clears_them_only_with_the_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    _register_service(tmp_path, monkeypatch)
    monkeypatch.setenv("WR_LEASE_ID", "lease_2")
    monkeypatch.delenv("WR_FLEET", raising=False)
    if marked:
        monkeypatch.setenv("WR_FLEET", "1")
    service = SessionService(on_prompt=_runs_a_new_child)
    service.add_session("ses_1", metadata={METADATA_KEY: {"runner": "run_1", "lease": "lease_1"}})
    service.add_session("ses_old", parent="ses_1")
    service.environments = {"ses_1": {"WR_LEASE_ID": "lease_1"}, "ses_old": {"WR_LEASE_ID": "lease_1"}}
    carrier = _carrier(SessionTransport(service), monotonic_clock=ManualMonotonicClock())
    request = DriveRequest(
        kind=DriveKind.RESUME,
        session_id="ses_1",
        directory=str(tmp_path),
        prompt="p",
        runner_id="run_1",
        lease_id="lease_2",
        autonomy=Autonomy.Normal,
    )
    path = write_request(tmp_path / "requests", request)

    drive = CliRunner().invoke(runner_group, ["opencode", "drive", "--request", str(path)], obj=carrier)

    assert drive.exit_code == 0, drive.output
    turn = service.environments["ses_1"]
    assert (turn["WR_LEASE_ID"], turn.get("WR_FLEET")) == ("lease_2", "1" if marked else None)
    children = (turn, turn) if marked else ({"WR_LEASE_ID": "lease_1"}, None)
    assert (service.environments["ses_old"], service.environments.get("ses_new")) == children

    left = dict(service.environments)
    opened: list[str] = []

    def execvp(file: str, argv: list[str]) -> None:
        del argv
        opened.append(file)

    monkeypatch.setattr("os.execvp", execvp)
    monkeypatch.delenv("WR_LEASE_ID")
    monkeypatch.setenv("WR_FLEET", "1")
    monkeypatch.setenv("WH_TOKEN", "fleet")
    monkeypatch.setenv("WH_URL", "https://hub.example")

    attend = CliRunner().invoke(runner_group, ["opencode", "attend", "ses_1"], obj=carrier)

    assert attend.exit_code == 0, attend.output
    assert len(opened) == 1
    if not marked:
        assert service.environments == left
        return
    for session_id in ("ses_1", "ses_old", "ses_new"):
        held = service.environments[session_id]
        assert not {"WR_FLEET", "WH_TOKEN", "WR_LEASE_ID"} & set(held)
        assert held["WH_URL"] == "https://hub.example"


def test_the_opencode_two_compatibility_proofs_core_reads_the_carriers_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register_service(tmp_path, monkeypatch)
    service = SessionService(on_prompt=_keeps_running)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    argv: Sequence[str] = [
        "opencode",
        "compatibility",
        "--binary",
        str(binary),
        "--evidence-dir",
        str(tmp_path / "evidence"),
        "--model",
        "p/m",
        "--variant",
        "high",
        "--allow-live-provider",
    ]

    answer = CliRunner().invoke(
        runner_group,
        list(argv),
        obj=_carrier(
            _RemovingTransport(service), children=_VersionOnly(SystemMonotonicClock()), monotonic_clock=_TrippingClock()
        ),
    )

    assert isinstance(answer.exception, _Reached), answer.output
    assert service.prompts
