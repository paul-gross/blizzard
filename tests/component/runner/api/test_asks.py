"""``POST /api/leases/{id}/asks`` — token-authorized like every other worker
verb, plus its open-lane ``GET /api/asks`` counterpart.

Exercised over a real store via TestClient: the route's 403/404/503 forms and the
worker-authorization resolver's second half, an open takeover naming a closed lease."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Unpack

from tests.support.config_inputs import create_runner_app
from tests.support.factory_fields import NewLeaseFields
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_store
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import connection_for_runner, record_takeover_in_unit
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.environments.recovery import BindingRelease
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease

_NOW = datetime(2026, 7, 23, 12, 0, 0, tzinfo=UTC)
_TOKEN = "the-lease-token"


def _app_with_store(tmp_path: Path):
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    return create_runner_app(config, store=store), store


def _seed_lease(store: SqlAlchemyRunnerStore, **overrides: Unpack[NewLeaseFields]) -> None:
    fields: NewLeaseFields = {
        "lease_id": "lease_1",
        "chunk_id": "ch_1",
        "graph_id": "gr_1",
        "node_id": "nd_build",
        "node_name": "build",
        "epoch": 1,
        "retries_max": 2,
        "created_at": _NOW,
    }
    fields.update(overrides)
    store.record_mint(new_mint(NewLease(**fields)))
    store.record_lease_token(fields["lease_id"], TokenHash(_TOKEN).hex, _NOW)


def test_404_for_an_unknown_lease(tmp_path: Path) -> None:
    app, _store = _app_with_store(tmp_path)
    with runner_client(app) as client:
        resp = client.post(
            "/api/leases/lease_ghost/asks", json={"question": "q?"}, headers={"X-Blizzard-Lease-Token": _TOKEN}
        )
    assert resp.status_code == 404


def test_403_for_a_missing_token(tmp_path: Path) -> None:
    app, store = _app_with_store(tmp_path)
    _seed_lease(store)
    with runner_client(app) as client:
        resp = client.post("/api/leases/lease_1/asks", json={"question": "q?"})
    assert resp.status_code == 403
    assert store.unforwarded_ask("lease_1") is None


def test_403_for_a_wrong_token(tmp_path: Path) -> None:
    app, store = _app_with_store(tmp_path)
    _seed_lease(store)
    with runner_client(app) as client:
        resp = client.post(
            "/api/leases/lease_1/asks", json={"question": "q?"}, headers={"X-Blizzard-Lease-Token": "nope"}
        )
    assert resp.status_code == 403
    assert store.unforwarded_ask("lease_1") is None


def test_200_records_the_ask_with_the_dedicated_header(tmp_path: Path) -> None:
    app, store = _app_with_store(tmp_path)
    _seed_lease(store)
    with runner_client(app) as client:
        resp = client.post(
            "/api/leases/lease_1/asks",
            json={"question": "which way?", "options": ["a", "b"]},
            headers={"X-Blizzard-Lease-Token": _TOKEN},
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["recorded"] is True
    assert body["lease_id"] == "lease_1"
    ask = store.unforwarded_ask("lease_1")
    assert ask is not None
    assert ask.question == "which way?"
    assert ask.options == ["a", "b"]


def test_a_closed_lease_is_404_not_403(tmp_path: Path) -> None:
    """A lease's own token still hashes correctly once closed — 404 (unknown/closed)
    takes precedence over ever reaching the token check."""
    app, store = _app_with_store(tmp_path)
    _seed_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="transitioned", closed_at=_NOW)
    with runner_client(app) as client:
        resp = client.post(
            "/api/leases/lease_1/asks", json={"question": "q?"}, headers={"X-Blizzard-Lease-Token": _TOKEN}
        )
    assert resp.status_code == 404


def test_an_open_takeover_authorizes_a_closed_reference_lease_but_refuses_the_ask(tmp_path: Path) -> None:
    """The resolver's other half: an open takeover's re-minted token authorizes its
    closed reference lease the same as an active lease's token would — a wrong token is
    still ``403`` — but an ask there is never forwarded, so it is refused ``409``."""
    app, store = _app_with_store(tmp_path)
    _seed_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW)
    takeover_token = "the-takeover-token"
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id="lease_1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
    )
    store.record_lease_token("lease_1", TokenHash(takeover_token).hex, _NOW)

    with runner_client(app) as client:
        forged = client.post(
            "/api/leases/lease_1/asks", json={"question": "q?"}, headers={"X-Blizzard-Lease-Token": "not-it"}
        )
        resp = client.post(
            "/api/leases/lease_1/asks", json={"question": "q?"}, headers={"X-Blizzard-Lease-Token": takeover_token}
        )
    assert forged.status_code == 403, forged.text
    assert resp.status_code == 409, resp.text
    assert "closed" in resp.json()["detail"]
    assert store.unforwarded_ask("lease_1") is None


def test_409_names_the_recovery_while_the_chunks_binding_is_released(tmp_path: Path) -> None:
    app, store = _app_with_store(tmp_path)
    _seed_lease(store)
    with connection_for_runner(store) as unit:
        store.record_binding_release(
            BindingRelease("ch_1", "route", 2, "ws", ("e1",), (1,), "throttled"), recorded_at=_NOW, transaction=unit
        )

    with runner_client(app) as client:
        resp = client.post(
            "/api/leases/lease_1/asks", json={"question": "q?"}, headers={"X-Blizzard-Lease-Token": _TOKEN}
        )

    assert resp.status_code == 409, resp.text
    assert resp.json() == {"detail": "chunk ch_1 is recovering or releasing its binding"}
    assert store.unforwarded_ask("lease_1") is None
