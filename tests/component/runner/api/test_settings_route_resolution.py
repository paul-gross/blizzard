"""The settings, host settings and workspace prompt routes over their declared services: a served host's two runners
kept apart while sharing the host's record, and each route's refusal on a host, a runner, or an app that lacks what it
serves."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.composed_host import config_of, host_runners, open_host
from tests.support.config_inputs import create_runner_app, load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_host, seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import make_store
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.api.wiring import HostRunnerRegistry
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.route_paths import runner_prefix
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")

_SIBLING = "rn_sibling"
_HOST = "/api/host/settings"
_PROMPT = "/api/host/workspaces/workspace-local/prompt"


@pytest.fixture
def two_runners(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient]:
    """A served host root over two runners, each with its own settings record."""
    monkeypatch.setenv("BZ_HOST_TOKEN", "host-token")
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\ntick_seconds = 5')
    with (tmp_path / "winter-host.toml").open("a") as written:
        written.write(f'\n[[runner]]\nid = "{_SIBLING}"\nname = "sibling"\nprojects = []\n')
    config = load_host_config(tmp_path)
    for runner_id, name in ((TEST_RUNNER_ID, config.runners[0].name), (_SIBLING, "sibling")):
        RunnerIdentityStore(make_store(url, runner_id).connections).record_runner_identity(
            RunnerIdentity(runner_id, name, datetime.now(UTC))
        )
        seal_runner_token(tmp_path, url, runner_id, "test-token")
    config = seed_host(config, {}, clock=SystemClock())
    ready, halted = seed_runners(config, clock=SystemClock())
    assert len(ready) == 2 and not halted
    opened = open_host(config, ready)
    hosted = build_hosted_app(config_of(host_runners(opened.host)[0]), opened)
    try:
        with TestClient(hosted.app) as client:
            yield client
    finally:
        hosted.close()
        opened.close()


def _settings(runner_id: str) -> str:
    return f"{runner_prefix(runner_id)}/api/settings"


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def _agents(client: TestClient, runner_id: str) -> object:
    return {row["key"]: row["value"] for row in _ok(client.get(_settings(runner_id)))["settings"]}["agents"]


def _exported_runners(client: TestClient) -> dict[str, object]:
    return {runner["id"]: runner.get("agents") for runner in _ok(client.get(f"{_HOST}/export"))["runner"]}


def _app(client: TestClient) -> FastAPI:
    return cast(FastAPI, client.app)


def test_a_runners_edit_moves_its_own_record_and_leaves_its_siblings_and_the_hosts(two_runners: TestClient) -> None:
    sibling = _ok(two_runners.get(_settings(_SIBLING)))
    host = _ok(two_runners.get(_HOST))
    revision = _ok(two_runners.get(_settings(TEST_RUNNER_ID)))["revision"]

    _ok(two_runners.patch(_settings(TEST_RUNNER_ID), headers={"If-Match": str(revision)}, json={"set": {"agents": 4}}))

    assert _agents(two_runners, TEST_RUNNER_ID) == 4
    assert _ok(two_runners.get(_settings(_SIBLING)))["revision"] == sibling["revision"]
    assert _ok(two_runners.get(_HOST))["revision"] == host["revision"]
    assert _ok(two_runners.get(f"{_settings(_SIBLING)}/changes"))["changes"][0]["revision"] == sibling["revision"]


def test_one_apply_reaches_both_runners_and_the_host_and_the_export_covers_them(two_runners: TestClient) -> None:
    document = {
        "tick_seconds": 7,
        "runner": [{"id": TEST_RUNNER_ID, "agents": 2}, {"id": _SIBLING, "agents": 3}],
    }

    _ok(two_runners.post(f"{_HOST}/apply", json=document))

    assert (_agents(two_runners, TEST_RUNNER_ID), _agents(two_runners, _SIBLING)) == (2, 3)
    assert _exported_runners(two_runners) == {TEST_RUNNER_ID: 2, _SIBLING: 3}
    assert _ok(two_runners.get(f"{_HOST}/export"))["tick_seconds"] == 7


def test_a_withdrawn_runner_answers_404_and_the_apply_and_export_leave_it_out(two_runners: TestClient) -> None:
    _app(two_runners).state.host_resolver.get(HostRunnerRegistry).withdraw(_SIBLING)

    for response in (
        two_runners.get(_settings(_SIBLING)),
        two_runners.get(f"{_settings(_SIBLING)}/changes"),
        two_runners.patch(_settings(_SIBLING), json={"set": {"agents": 1}}),
    ):
        assert (response.status_code, response.json()) == (404, {"detail": f"no runner {_SIBLING} on this host"})
    assert set(_exported_runners(two_runners)) == {TEST_RUNNER_ID}
    refused = two_runners.post(f"{_HOST}/apply", json={"runner": [{"id": _SIBLING, "agents": 1}]})
    assert (refused.status_code, refused.json()["code"]) == (422, "runner_unknown")


def test_a_halted_runner_answers_503_naming_its_halt(two_runners: TestClient) -> None:
    halted = HaltedRunner("broken", "rn_broken", ("failed to start at worker_shell: no shell",))
    _app(two_runners).state.host_resolver.get(HostRunnerRegistry).halt(halted)

    for response in (
        two_runners.get(_settings("rn_broken")),
        two_runners.get(f"{_settings('rn_broken')}/changes"),
        two_runners.patch(_settings("rn_broken"), json={"set": {"agents": 1}}),
    ):
        assert (response.status_code, response.json()) == (503, {"detail": halted.describe()})


@pytest.mark.parametrize(
    ("method", "path", "body", "label"),
    [
        ("GET", "/api/settings", None, "runner settings"),
        ("GET", "/api/settings/changes", None, "runner settings"),
        ("PATCH", "/api/settings", {"set": {"agents": 1}}, "runner settings authoring"),
        ("GET", _HOST, None, "host settings"),
        ("GET", f"{_HOST}/changes", None, "host settings"),
        ("PATCH", _HOST, {"set": {"tick_seconds": 1}}, "host settings authoring"),
        ("POST", f"{_HOST}/apply", {}, "host settings apply"),
        ("GET", f"{_HOST}/export", None, "host settings apply"),
        ("GET", _PROMPT, None, "host records"),
        ("PUT", _PROMPT, {"prompt": "x"}, "host records"),
        ("DELETE", _PROMPT, None, "host records"),
    ],
)
def test_an_app_built_without_a_host_refuses_each_route_by_the_service_it_lacks(
    tmp_path: Path, method: str, path: str, body: dict[str, object] | None, label: str
) -> None:
    app = create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))
    client = TestClient(app) if path.startswith("/api/host") else runner_client(app)

    with client:
        response = client.request(method, path, json=body)

    assert (response.status_code, response.json()) == (
        503,
        {"detail": f"{label} not wired — start via `winter-fleet runner host`"},
    )
