"""How a runner route resolves its services on an app built without a host root: from the child the app opens for
each runner it serves, a closed runner child answering as that runner withdrawn and any other closed scope not."""

from __future__ import annotations

from pathlib import Path

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi.testclient import TestClient

from blizzard.runner.api.app_roles import BorrowedRunner
from blizzard.runner.config import RunnerConfig
from blizzard.runner.route_paths import runner_prefix
from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import sole_runner_id
from tests.support.runner_fakes import make_store, make_stores
from tests.support.runner_probe import PROBE_PATH, mount_runner_probe


@inject_sync
def _probe(borrowed: FromDishka[BorrowedRunner]) -> dict[str, bool]:
    return {"stores": borrowed.stores is not None}


def test_a_runner_route_resolves_from_the_child_the_app_opens_for_its_runner(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    stored = create_runner_app(
        RunnerConfig(root=tmp_path, db_url=db_url), runner_stores=make_stores(make_store(db_url))
    )
    store_less = create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))
    for app in (stored, store_less):
        mount_runner_probe(app, _probe)

    with TestClient(stored) as with_stores, TestClient(store_less) as without:
        assert with_stores.get(runner_prefix(sole_runner_id(stored)) + PROBE_PATH).json() == {"stores": True}
        assert without.get(runner_prefix(sole_runner_id(store_less)) + PROBE_PATH).json() == {"stores": False}


def test_a_closed_runner_child_answers_the_withdrawn_runners_404(tmp_path: Path) -> None:
    app = create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))
    mount_runner_probe(app, _probe)
    runner_id = sole_runner_id(app)

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get(runner_prefix(runner_id) + PROBE_PATH).status_code == 200
        (child,) = app.state.host_free_runners
        child.close()
        response = client.get(runner_prefix(runner_id) + PROBE_PATH)

    assert (response.status_code, response.json()) == (404, {"detail": f"no runner {runner_id} on this host"})


def test_a_closed_host_scope_is_not_answered_as_a_withdrawn_runner(tmp_path: Path) -> None:
    app = create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))
    mount_runner_probe(app, _probe)
    runner_id = sole_runner_id(app)

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get(runner_prefix(runner_id) + PROBE_PATH).status_code == 200
        app.state.host_free.close()
        response = client.get(runner_prefix(runner_id) + PROBE_PATH)

    assert response.status_code == 500
