"""``winter-fleet runner opencode attend`` closes its command container before it hands the process to the attended
binary, and a binary it cannot run still answers ``cannot run`` with exit 1."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from tests.support.opencode_v2_session_service import REGISTRATION, SessionService, SessionTransport
from tests.support.worker_http import bind_local_only
from winter_fleet.cli import command_root
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.children import RunnerCliCollaborators
from winter_fleet.runner.harness.opencode_v2.request import METADATA_KEY


def _register_service(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    path = home / ".local" / "state" / "opencode" / "service.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(asdict(REGISTRATION)))


def _carrier() -> RunnerCliCollaborators:
    service = SessionService()
    service.add_session("ses_1", metadata={METADATA_KEY: {"runner": "run_1", "lease": "lease_1"}})
    return replace(RunnerCliCollaborators.extending(bind_local_only().collaborators), service=SessionTransport(service))


def _recording_closes(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    original = command_root.build_container

    def build(*args: Any, **kwargs: Any) -> Any:
        container = original(*args, **kwargs)
        close = container.close

        def closing(failure: BaseException | None) -> None:
            close(failure)
            events.append("closed")

        monkeypatch.setattr(container, "close", closing)
        return container

    monkeypatch.setattr(command_root, "build_container", build)


def test_attend_closes_its_container_before_it_execs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _register_service(tmp_path, monkeypatch)
    events: list[str] = []
    _recording_closes(monkeypatch, events)

    def execvp(file: str, argv: list[str]) -> None:
        events.append(f"exec {' '.join(argv)}")

    monkeypatch.setattr("os.execvp", execvp)

    answer = CliRunner().invoke(
        runner_group, ["opencode", "attend", "ses_1", "--opencode", "my-opencode"], obj=_carrier()
    )

    assert answer.exit_code == 0, answer.output
    assert events == ["closed", "exec my-opencode --session ses_1"]


def test_attend_answers_cannot_run_when_the_exec_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _register_service(tmp_path, monkeypatch)
    events: list[str] = []
    _recording_closes(monkeypatch, events)

    def execvp(file: str, argv: list[str]) -> None:
        events.append("exec")
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr("os.execvp", execvp)

    answer = CliRunner().invoke(
        runner_group, ["opencode", "attend", "ses_1", "--opencode", "no-such-opencode"], obj=_carrier()
    )

    assert answer.exit_code == 1
    assert "cannot run `no-such-opencode`" in answer.output
    assert events == ["closed", "exec"]
