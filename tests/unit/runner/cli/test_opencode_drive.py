"""``winter-fleet runner opencode drive`` and ``attend`` with no managed service: ``drive`` still writes a ``failed``
result naming the service, and a request it cannot read fails it without one; ``attend`` fails and opens nothing."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.opencode_v2.errors import ErrorKind
from winter_fleet.runner.harness.opencode_v2.request import DriveKind, DriveRequest, write_request
from winter_fleet.runner.harness.opencode_v2.result import Outcome, parse_result


def test_no_registered_service_writes_a_failed_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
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
    answer = CliRunner().invoke(runner_group, ["opencode", "drive", "--request", str(path)])
    assert answer.exit_code == 0, answer.output
    result = parse_result(answer.output)
    assert result is not None and result.outcome is Outcome.FAILED
    assert result.error is not None and result.error.kind is ErrorKind.SERVICE
    assert not path.exists()


def test_an_unreadable_request_fails_the_command(tmp_path: Path) -> None:
    answer = CliRunner().invoke(runner_group, ["opencode", "drive", "--request", str(tmp_path / "absent.json")])
    assert answer.exit_code != 0
    assert parse_result(answer.output) is None


def test_attend_with_no_registered_service_fails_before_opening_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    opened: list[list[str]] = []

    def execvp(file: str, argv: list[str]) -> None:
        del file
        opened.append(argv)

    monkeypatch.setattr("os.execvp", execvp)
    answer = CliRunner().invoke(runner_group, ["opencode", "attend", "ses_1"])
    assert answer.exit_code != 0
    assert "no OpenCode service holds the session" in answer.output
    assert opened == []
