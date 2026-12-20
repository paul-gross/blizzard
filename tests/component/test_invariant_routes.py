"""The invariant checker served on request: ``GET /api/admin/invariants`` on the hub, run by hub administrators alone,
and ``GET /api/host/invariants`` on the runner host's human lane. Each answers its half's breaches as
``{invariant, detail}`` and refuses a second run while one holds the lock with ``409``."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from tests.support.config_inputs import create_runner_app
from tests.support.host_files import one_workspace
from tests.support.runner_fakes import FIXTURE_RUNNER_ID, FakeProbe, migrated_store_at
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_tenant,
    runner_token,
    seed_hub_admin,
    seed_runner,
    seed_session,
    seed_user,
    stamp,
)
from winter_fleet.auth_core import Role
from winter_fleet.foundation.invariants import Violation
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.api.auth_session import TENANT_HEADER
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.observability.invariants import HubInvariantCheck
from winter_fleet.hub.store import schema as hub_schema
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.status.invariants import HostInvariantCheck
from winter_fleet.runner.store import schema as runner_schema
from winter_fleet.tools.invariants import runner_invariants
from winter_fleet.wire.invariants import INVARIANTS_IN_PROGRESS

_NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
_HUB_ROUTE = "/api/admin/invariants"
_HOST_ROUTE = "/api/host/invariants"


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)


def _hub_admin(hub: HubHarness) -> dict[str, str]:
    user = seed_user(hub, username="hal", role=Role.PENDING)
    seed_hub_admin(hub.engine, user.user_id)
    return {"Authorization": f"Bearer {seed_session(hub, user)}"}


class _Held:
    """A checker whose run signals ``entered`` and waits on ``release``."""

    def __init__(self) -> None:
        self.entered, self.release = threading.Event(), threading.Event()

    def run(self, *, after_recovery: bool = False) -> list[Violation]:
        self.entered.set()
        self.release.wait(timeout=10)
        return []


def test_the_hub_route_refuses_a_request_with_no_session(hub: HubHarness) -> None:
    assert hub.client.get(_HUB_ROUTE).status_code == 401


def test_the_hub_route_refuses_a_tenant_admin_who_is_no_hub_administrator(hub: HubHarness) -> None:
    session = seed_session(hub, seed_user(hub, username="tia", role=Role.ADMIN))

    response = hub.client.get(
        _HUB_ROUTE, headers={"Authorization": f"Bearer {session}", TENANT_HEADER: default_tenant(hub.engine)}
    )

    assert response.status_code == 403


def test_the_hub_route_refuses_a_runner_principal(hub: HubHarness) -> None:
    seed_runner(hub, "r1")

    response = hub.client.get(
        _HUB_ROUTE, headers={"Authorization": f"Bearer {runner_token('r1')}", TENANT_HEADER: default_tenant(hub.engine)}
    )

    assert response.status_code == 403


def test_a_hub_administrator_reads_an_empty_list_from_a_clean_store(hub: HubHarness) -> None:
    response = hub.client.get(_HUB_ROUTE, headers=_hub_admin(hub))

    assert (response.status_code, response.json()) == (200, {"violations": []})


def test_a_seeded_hub_breach_comes_back_as_its_slug_and_detail(hub: HubHarness) -> None:
    with hub.engine.begin() as conn:
        for _ in range(2):
            conn.execute(
                sa.insert(hub_schema.delivery_repo_landed).values(
                    stamp(
                        hub_schema.delivery_repo_landed,
                        chunk_id="ch_1",
                        repo="toy-api",
                        commit_hash="abc",
                        landed_at=_NOW,
                    )
                )
            )

    response = hub.client.get(_HUB_ROUTE, headers=_hub_admin(hub))

    assert response.status_code == 200
    assert {"invariant": "hub:per-repo-land-idempotent", "detail": "chunk ch_1 repo toy-api landed 2 times"} in (
        response.json()["violations"]
    )
    assert all(set(v) == {"invariant", "detail"} for v in response.json()["violations"])


def test_a_hub_check_while_another_runs_answers_409(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    headers = _hub_admin(hub)
    check = hub.process.resolver.get(HubInvariantCheck)
    held = _Held()
    monkeypatch.setattr(check, "_checker", held)
    running = threading.Thread(target=lambda: hub.client.get(_HUB_ROUTE, headers=headers))
    running.start()
    assert held.entered.wait(timeout=10)

    try:
        refused = hub.client.get(_HUB_ROUTE, headers=headers)
    finally:
        held.release.set()
        running.join(timeout=10)

    assert refused.status_code == 409
    assert refused.headers["content-type"] == "application/problem+json"
    assert refused.json() == {
        "type": INVARIANTS_IN_PROGRESS,
        "title": "Invariant check in progress",
        "detail": "another invariant check is running — try again when it finishes",
        "instance": _HUB_ROUTE,
        "status": 409,
        "code": "invariants_in_progress",
    }
    assert hub.client.get(_HUB_ROUTE, headers=headers).status_code == 200


def _runner_config(tmp_path: Path) -> RunnerConfig:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
    )
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    return config


def test_the_host_route_answers_a_seeded_breach_as_its_slug_and_detail(tmp_path: Path) -> None:
    config = _runner_config(tmp_path)
    engine = create_engine_from_url(config.db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(runner_schema.runner_identity).values(
                runner_id=FIXTURE_RUNNER_ID, runner_name="r", registered_at=_NOW
            )
        )
        conn.execute(
            sa.insert(runner_schema.outbound_buffer).values(
                runner_id=FIXTURE_RUNNER_ID, seq=1, kind="lease.minted", payload="{}", created_at=_NOW
            )
        )
    check = HostInvariantCheck(runner_invariants(engine, process=FakeProbe()))
    client = TestClient(create_runner_app(config, services={HostInvariantCheck: check}))

    response = client.get(_HOST_ROUTE)

    assert response.status_code == 200
    assert response.json() == {
        "violations": [
            {
                "invariant": "runner:outbox-counter-above-seq",
                "detail": f"runner {FIXTURE_RUNNER_ID}: outbound lane retains seq 1 but has no counter",
            }
        ]
    }


def test_the_host_route_runs_the_live_process_check(tmp_path: Path) -> None:
    calls: list[bool] = []

    class _Recording:
        def run(self, *, after_recovery: bool = False) -> list[Violation]:
            calls.append(after_recovery)
            return []

    client = TestClient(
        create_runner_app(_runner_config(tmp_path), services={HostInvariantCheck: HostInvariantCheck(_Recording())})
    )

    assert (client.get(_HOST_ROUTE).json(), calls) == ({"violations": []}, [True])


def test_a_host_check_while_another_runs_answers_409(tmp_path: Path) -> None:
    held = _Held()
    check = HostInvariantCheck(held)
    client = TestClient(create_runner_app(_runner_config(tmp_path), services={HostInvariantCheck: check}))
    running = threading.Thread(target=lambda: client.get(_HOST_ROUTE))
    running.start()
    assert held.entered.wait(timeout=10)

    try:
        refused = client.get(_HOST_ROUTE)
    finally:
        held.release.set()
        running.join(timeout=10)

    assert refused.status_code == 409
    assert refused.headers["content-type"] == "application/problem+json"
    body = refused.json()
    assert (body["type"], body["code"], body["detail"]) == (
        INVARIANTS_IN_PROGRESS,
        "invariants_in_progress",
        "an invariant check is in progress",
    )
    assert client.get(_HOST_ROUTE).status_code == 200


def test_the_host_route_refuses_503_on_an_app_handed_no_check(tmp_path: Path) -> None:
    refused = TestClient(create_runner_app(_runner_config(tmp_path))).get(_HOST_ROUTE)

    assert (refused.status_code, refused.json()["detail"]) == (
        503,
        "host invariant check not wired — start via `winter-fleet runner host`",
    )
