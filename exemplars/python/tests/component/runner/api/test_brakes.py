"""A runner's brakes route over a served host root with one runner (component tier)."""

# exemplar: bzh:dependency-injection. Production mounts a runner router on a per-runner lane in ``create_app``; here it
# mounts on one behind the same binding, so each request resolves from the bound runner's child.

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.runner.app import HostedApp, Lane, build_hosted_app
from blizzard.runner.composition import build_host_process
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_config import BuiltRunner
from blizzard.runner.host_root import open_host
from blizzard.runner.throttle.pause import IReadPauseRepository
from exemplar.runner.api import brakes
from tests.support.host_files import host_config_of
from tests.support.runner_fakes import make_store

_RUNNER = "rn_brakes"


@pytest.fixture
def hosted(tmp_path: Path) -> Iterator[HostedApp]:
    config = dataclasses.replace(
        RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}"), runner_id=_RUNNER
    )
    make_store(config.db_url)
    host_config = host_config_of(config)
    served = build_hosted_app(
        config, open_host(build_host_process(host_config), host_config, (BuiltRunner(_RUNNER, config),))
    )
    Lane((), (brakes.router,), per_runner=True).mount(served.app)
    routes = served.app.router.routes
    routes.insert(0, routes.pop())  # ahead of the embedded frontend's catch-all
    try:
        yield served
    finally:
        served.close()


def _child(hosted: HostedApp) -> OwnedChild:
    assert hosted.opened is not None
    (child,) = hosted.opened.children
    return child


def test_the_brakes_route_answers_its_runners_brakes(hosted: HostedApp) -> None:
    with TestClient(hosted.app) as client:
        resp = client.get(f"/runners/{_RUNNER}/api/brakes")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"local_paused": False, "hub_paused": False}


def test_each_request_reads_the_port_its_runners_child_holds(
    hosted: HostedApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _child(hosted).resolver.get(IReadPauseRepository)
    read: list[object] = []
    local_paused = type(held).local_paused

    def recording(pause: IReadPauseRepository) -> bool:
        read.append(pause)
        return local_paused(pause)

    monkeypatch.setattr(type(held), "local_paused", recording)
    with TestClient(hosted.app) as client:
        assert client.get(f"/runners/{_RUNNER}/api/brakes").status_code == 200

    assert read == [held]


def test_a_runner_the_host_does_not_serve_answers_404(hosted: HostedApp) -> None:
    with TestClient(hosted.app) as client:
        resp = client.get("/runners/nope/api/brakes")

    assert (resp.status_code, resp.json()) == (404, {"detail": "no runner nope on this host"})
