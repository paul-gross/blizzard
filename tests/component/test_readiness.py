"""Readiness — the ``/api/ready`` probe: the real SQLAlchemy store-status reader over a real migrated store, through
the HTTP surface."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.support.config_inputs import create_runner_app
from tests.support.daemons import Daemon
from winter_fleet.foundation.store.readiness import ReadinessService
from winter_fleet.foundation.store.status import StoreStatus
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.hosting.model import HaltedRunner


def test_ready_probe_true_against_migrated_store(daemon: Daemon, tmp_path: Path) -> None:
    config = daemon.init(tmp_path)
    app = daemon.build_hosted_app(config)
    with TestClient(app) as client:
        response = client.get("/api/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["store_reachable"] is True
    assert body["store_revision"] == body["expected_revision"]


def test_ready_probe_false_on_unmigrated_store(daemon: Daemon, tmp_path: Path) -> None:
    config = daemon.init(tmp_path)
    # Roll the store behind the code's head — a version skew the probe must surface.
    daemon.migration_runner(config).downgrade("base")
    app = daemon.build_hosted_app(config)
    with TestClient(app) as client:
        response = client.get("/api/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert body["store_reachable"] is True


def test_ready_probe_false_without_a_readiness_service(daemon: Daemon) -> None:
    # The export/unit app builds without a readiness service wired; the probe is honest.
    app = daemon.build_app()
    with TestClient(app) as client:
        response = client.get("/api/ready")
    assert response.status_code == 200
    expected: dict[str, object] = {
        "ready": False,
        "store_reachable": False,
        "store_revision": None,
        "expected_revision": None,
        "detail": "readiness service not wired (store-free app)",
    }
    if daemon.name == "runner":
        expected["detail"] = "readiness service not wired (host-free app)"
        expected["runners"] = [{"name": "runner-local", "runner_id": "runner-local", "state": "serving"}]
    assert response.json() == expected


class _AtRevision:
    def __init__(self, revision: str) -> None:
        self._revision = revision

    def read_status(self) -> StoreStatus:
        return StoreStatus(reachable=True, revision=self._revision)


def _host_free_config(tmp_path: Path) -> RunnerConfig:
    return RunnerConfig(root=tmp_path, db_url="sqlite://", name="runner-local")


def test_a_host_free_app_lists_its_halted_runners_beside_the_one_it_serves(tmp_path: Path) -> None:
    halted = HaltedRunner(name="broken", id="rn_broken", errors=("no subscription",))
    app = create_runner_app(_host_free_config(tmp_path), halted=(halted,))
    with TestClient(app) as client:
        body = client.get("/api/ready").json()
    assert (body["ready"], body["detail"]) == (False, "readiness service not wired (host-free app)")
    assert body["runners"] == [
        {"name": "runner-local", "runner_id": "runner-local", "state": "serving"},
        {"name": "broken", "runner_id": "rn_broken", "state": "halted"},
    ]


def test_an_app_built_without_a_host_root_answers_with_the_readiness_it_is_handed(tmp_path: Path) -> None:
    readiness = ReadinessService(_AtRevision("head"), expected_revision="head")
    app = create_runner_app(_host_free_config(tmp_path), services={ReadinessService | None: readiness})
    with TestClient(app) as client:
        body = client.get("/api/ready").json()
    assert (body["ready"], body["store_reachable"], body["store_revision"]) == (True, True, "head")
