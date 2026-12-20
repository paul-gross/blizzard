"""The human web lane's gate runs ahead of the binding of the runner a request names: an unauthenticated request for a
runner the host does not serve is refused as unauthenticated, and only a signed-in one learns the runner is unknown."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.support.config_inputs import create_runner_app
from tests.support.runner_sign_in import SignIn
from winter_fleet.runner.auth.roles import Role
from winter_fleet.runner.auth.session import RunnerSession, SessionCookie
from winter_fleet.runner.config import RunnerConfig

_RUNNER = "rn_served"


def _client(tmp_path: Path, sign_in: SignIn) -> TestClient:
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'host.db'}", runner_id=_RUNNER)
    return TestClient(create_runner_app(config, overrides=sign_in.overrides))


def test_an_unauthenticated_request_for_an_unknown_runner_is_refused_before_the_runner_is_looked_up(
    tmp_path: Path,
) -> None:
    with _client(tmp_path, SignIn(_RUNNER)) as client:
        response = client.get("/runners/rn_unknown/api/dashboard")

    assert response.status_code == 401, response.text


def test_a_signed_in_request_for_an_unknown_runner_finds_no_such_runner(tmp_path: Path) -> None:
    sign_in = SignIn(_RUNNER)
    now = datetime.now(UTC)
    with _client(tmp_path, sign_in) as client:
        client.cookies.set(
            sign_in.names.session,
            SessionCookie(sign_in.secret).mint(RunnerSession("alice", Role.CONTRIBUTOR, now, now + timedelta(hours=1))),
        )
        response = client.get("/runners/rn_unknown/api/dashboard")

    assert response.status_code == 404, response.text
