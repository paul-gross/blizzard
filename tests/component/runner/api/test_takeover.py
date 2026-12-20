"""``POST``/``PATCH /chunks/{id}/takeovers``.

Exercised over a real store via TestClient: the route's shape, its 409/503/404 forms,
and the store-derivation it delegates to (:class:`TakeoverService`, pinned at the
domain level by ``tests/component/runner/lifecycle/test_takeover.py``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Unpack

from httpx2 import Response

from tests.support.config_inputs import create_runner_app
from tests.support.factory_fields import NewLeaseFields
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    FakeHarness,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_store,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from tests.support.runner_units import bound_runner_id
from tests.support.takeover_unit import held_reads, record_requeue_in_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.takeover import TakeoverService
from winter_fleet.wire.takeover import (
    CHUNK_NOT_TAKEABLE,
    LIVE_WORKER_CONFLICT,
    SUBMISSION_PENDING,
    TAKEOVER_ENDED,
    TAKEOVER_NOT_FOUND,
    TAKEOVER_OWNER_UNAVAILABLE,
)

_NOW = datetime(2026, 7, 17, 12, 0, 0, tzinfo=UTC)


def _app_with_takeover(
    tmp_path: Path,
    *,
    clock: FixedClock | None = None,
    probe: FakeProbe | None = None,
    harnesses: HarnessRegistry | None = None,
):
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100), verdict=None
    )
    resolved_harnesses = (
        harnesses
        if harnesses is not None
        else HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness)})
    )
    service = TakeoverService(
        clock or FixedClock(_NOW),
        probe or FakeProbe(),
        takeover=store,
        held=held_reads(store),
        transactions=store,
        runner_id=bound_runner_id(store),
        elicitations=store,
        local_api_url="http://127.0.0.1:8431",
        workspaces=single_workspace(FakeProvider({})),
        harnesses_for_lease=lambda _lease_id: resolved_harnesses,
    )
    return create_runner_app(
        config,
        store=store,
        services={TakeoverService: service},
    ), store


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
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)


def _assert_refused(resp: Response, status: int, kind: str) -> None:
    """A typed refusal that keeps the released string ``detail`` beside its ``code``."""
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"] == "application/problem+json"
    body = resp.json()
    assert body["type"] == kind
    assert body["code"] == kind.removeprefix("urn:blizzard:problem:").replace("-", "_")
    assert isinstance(body["detail"], str)


def test_503_when_takeover_service_unwired(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    with runner_client(create_runner_app(config)) as client:
        assert client.post("/api/chunks/ch_1/takeovers", json={}).status_code == 503
        assert client.patch("/api/chunks/ch_1/takeovers/tko_1").status_code == 503


def test_open_over_a_parked_chunk_returns_the_interactive_command(tmp_path: Path) -> None:
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/takeovers", json={})

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["command"] == "cd /ws/e1 && claude --resume sess-a"
    assert body["workdir"] == "/ws/e1"
    assert body["harness_id"] == "claude_code"
    assert body["takeover_id"]
    # The bounded takeover env rides the response — BLIZZARD_* identity
    # plus PATH/HOME, never the daemon's full child env or the printable command.
    assert body["env"]["BLIZZARD_CHUNK_ID"] == "ch_1"
    assert body["env"]["BLIZZARD_LEASE_ID"] == "lease_1"
    assert body["env"]["BLIZZARD_SESSION_ID"] == "sess-a"
    assert body["env"]["BLIZZARD_LEASE_TOKEN"]
    assert body["env"]["BLIZZARD_LEASE_TOKEN"] not in body["command"]
    assert body["env"]["PATH"] == "/daemon/venv/bin:/usr/bin"
    assert "TERM" not in body["env"]
    assert "FAKE_PASSTHROUGH_SECRET" not in body["env"]
    assert store.open_takeover_for_chunk("ch_1") is not None


def test_open_without_force_over_a_live_worker_is_409(tmp_path: Path) -> None:
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)  # active, not parked — a live attempt

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/takeovers", json={})

    _assert_refused(resp, 409, LIVE_WORKER_CONFLICT)
    assert store.open_takeover_for_chunk("ch_1") is None


def test_unknown_recorded_owner_blocks_takeover_as_409_without_opening_one(tmp_path: Path) -> None:
    app, store = _app_with_takeover(tmp_path, harnesses=HarnessRegistry({}))
    _seed_lease(store)
    with store.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE leases SET harness_id = 'missing' WHERE lease_id = 'lease_1'")
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/takeovers", json={})

    _assert_refused(resp, 409, TAKEOVER_OWNER_UNAVAILABLE)
    assert "unknown coding harness 'missing'" in resp.json()["detail"]
    assert store.open_takeover_for_chunk("ch_1") is None


def test_unavailable_recorded_owner_blocks_takeover_as_409_without_opening_one(tmp_path: Path) -> None:
    # Registered but with no adapter — the typed 409, never an unhandled 500.
    app, store = _app_with_takeover(tmp_path, harnesses=HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding()}))
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/takeovers", json={})

    _assert_refused(resp, 409, TAKEOVER_OWNER_UNAVAILABLE)
    assert CLAUDE_CODE_HARNESS_ID in resp.json()["detail"]
    assert store.open_takeover_for_chunk("ch_1") is None


def test_open_with_force_over_a_live_worker_kills_it_and_fences_the_epoch(tmp_path: Path) -> None:
    probe = FakeProbe(alive={(100, "start-100")})
    app, store = _app_with_takeover(tmp_path, probe=probe)
    _seed_lease(store)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/takeovers", json={"force": True})

    assert resp.status_code == 201, resp.text
    assert probe.killed == [100]
    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.fence_epoch == 2


def test_open_over_a_needs_human_chunk_with_a_requeue_pending_is_409(tmp_path: Path) -> None:
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW)
    record_requeue_in_unit(store, chunk_id="ch_1", at=_NOW + timedelta(seconds=1))  # after the lease: not yet consumed

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/takeovers", json={})

    _assert_refused(resp, 409, CHUNK_NOT_TAKEABLE)
    assert store.open_takeover_for_chunk("ch_1") is None


def test_forced_open_over_a_buffered_submission_is_409(tmp_path: Path) -> None:
    probe = FakeProbe(alive={(100, "start-100")})
    app, store = _app_with_takeover(tmp_path, probe=probe)
    _seed_lease(store)
    store.enqueue_outbound(
        kind="completion.submitted", chunk_id="ch_1", lease_id="lease_1", payload="{}", created_at=_NOW
    )

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/takeovers", json={"force": True})

    _assert_refused(resp, 409, SUBMISSION_PENDING)
    assert store.open_takeover_for_chunk("ch_1") is None
    assert probe.killed == []


def test_a_second_open_while_one_is_open_is_409(tmp_path: Path) -> None:
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        first = client.post("/api/chunks/ch_1/takeovers", json={})
        assert first.status_code == 201, first.text
        second = client.post("/api/chunks/ch_1/takeovers", json={})

    _assert_refused(second, 409, CHUNK_NOT_TAKEABLE)


def test_end_marks_the_takeover_closed(tmp_path: Path) -> None:
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        opened = client.post("/api/chunks/ch_1/takeovers", json={}).json()
        end = client.patch(f"/api/chunks/ch_1/takeovers/{opened['takeover_id']}")

    assert end.status_code == 200, end.text
    assert end.json() == {"takeover_id": opened["takeover_id"], "ended": True}
    assert store.open_takeover_for_chunk("ch_1") is None


def test_end_with_no_open_takeover_on_the_chunk_succeeds_idempotently(tmp_path: Path) -> None:
    """Ending a takeover already ended — or never opened — is the desired state:
    it succeeds rather than 404ing, which is what lets the CLI's own ``finally``
    exit cleanly after ``Pull`` closes the takeover first."""
    app, _store = _app_with_takeover(tmp_path)

    with runner_client(app) as client:
        resp = client.patch("/api/chunks/ch_1/takeovers/tko_bogus")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"takeover_id": "tko_bogus", "ended": True}


def test_end_of_an_id_never_opened_while_a_different_takeover_holds_the_chunk_is_404_not_found(
    tmp_path: Path,
) -> None:
    """The real conflict this stays strict about: a *different* takeover genuinely holds
    the chunk right now, and the named one was never opened on it."""
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        client.post("/api/chunks/ch_1/takeovers", json={})
        resp = client.patch("/api/chunks/ch_1/takeovers/tko_bogus")

    _assert_refused(resp, 404, TAKEOVER_NOT_FOUND)
    assert store.open_takeover_for_chunk("ch_1") is not None


def test_end_of_an_ended_takeover_while_a_later_one_holds_the_chunk_is_404_ended(tmp_path: Path) -> None:
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        first = client.post("/api/chunks/ch_1/takeovers", json={}).json()
        assert client.patch(f"/api/chunks/ch_1/takeovers/{first['takeover_id']}").status_code == 200
        second = client.post("/api/chunks/ch_1/takeovers", json={})
        assert second.status_code == 201, second.text
        resp = client.patch(f"/api/chunks/ch_1/takeovers/{first['takeover_id']}")

    _assert_refused(resp, 404, TAKEOVER_ENDED)
    held = store.open_takeover_for_chunk("ch_1")
    assert held is not None and held.takeover_id == second.json()["takeover_id"]


def test_end_already_ended_by_someone_else_succeeds_idempotently(tmp_path: Path) -> None:
    """The exact race this fixes: something else (``Pull``, or a retried end-PATCH) already
    closed this same takeover — ending it again is a no-op, not a 404."""
    app, store = _app_with_takeover(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    with runner_client(app) as client:
        opened = client.post("/api/chunks/ch_1/takeovers", json={}).json()
        store.record_takeover_end(takeover_id=opened["takeover_id"], ended_at=_NOW)
        resp = client.patch(f"/api/chunks/ch_1/takeovers/{opened['takeover_id']}")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"takeover_id": opened["takeover_id"], "ended": True}
