"""``POST /chunks/{id}/requeues``.

Exercised over a real store via TestClient: the route's shape, its 409/503 forms, and
the store-derivation it delegates to :class:`RequeueService`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx2 import Response

from tests.support.config_inputs import create_runner_app
from tests.support.registry_overrides import owned_ref
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_store
from tests.support.runner_mint import new_mint
from tests.support.runner_units import bound_runner_id
from tests.support.takeover_unit import connection_for_runner, record_takeover_in_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import REQUEUE_NOTED
from winter_fleet.foundation.registry.internal.overrides import OverrideSet
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.environments.recovery import BindingRelease
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.operator.requeue import RequeueService
from winter_fleet.wire.requeue import CHUNK_NOT_REQUEUEABLE, REQUEUE_BLOCKED_BY_TAKEOVER

_NOW = datetime(2026, 7, 17, 12, 0, 0, tzinfo=UTC)
_LATER = datetime(2026, 7, 17, 13, 0, 0, tzinfo=UTC)  # strictly after the seeded lease's _NOW


def _app_with_requeue(tmp_path: Path, *, clock: FixedClock | None = None):
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    service = RequeueService(store, store, store, store, bound_runner_id(store), clock or FixedClock(_LATER))

    def overrides(registry: RecordingRegistry) -> OverrideSet:
        replaced = OverrideSet(registry)
        replaced.replace_value(owned_ref(registry, RequeueService), service)
        return replaced

    return create_runner_app(
        config,
        overrides=overrides,
        store=store,
    ), store


def _seed_escalated_chunk(store: SqlAlchemyRunnerStore) -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW)


def _assert_refused(resp: Response, kind: str) -> None:
    """A typed ``409`` that keeps the released string ``detail`` beside its ``code``."""
    assert resp.status_code == 409, resp.text
    assert resp.headers["content-type"] == "application/problem+json"
    body = resp.json()
    assert body["type"] == kind
    assert body["code"] == kind.removeprefix("urn:blizzard:problem:").replace("-", "_")
    assert isinstance(body["detail"], str)


def test_503_when_requeue_service_unwired(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    with runner_client(create_runner_app(config)) as client:
        assert client.post("/api/chunks/ch_1/requeues").status_code == 503


def test_requeue_over_an_escalated_chunk_returns_202(tmp_path: Path) -> None:
    app, store = _app_with_requeue(tmp_path)
    _seed_escalated_chunk(store)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/requeues")

    assert resp.status_code == 202, resp.text
    assert resp.json() == {"chunk_id": "ch_1", "requeued": True}
    assert "ch_1" in store.pending_requeue_chunk_ids()


def test_requeue_while_a_takeover_is_open_is_409(tmp_path: Path) -> None:
    app, store = _app_with_requeue(tmp_path)
    _seed_escalated_chunk(store)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
    )

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/requeues")

    _assert_refused(resp, REQUEUE_BLOCKED_BY_TAKEOVER)
    assert store.pending_requeue_chunk_ids() == set()


def test_requeue_a_chunk_that_is_not_needs_human_is_409(tmp_path: Path) -> None:
    app, store = _app_with_requeue(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )  # active, never closed — not needs_human

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/requeues")

    _assert_refused(resp, CHUNK_NOT_REQUEUEABLE)


def test_requeue_a_needs_human_chunk_holding_no_environment_is_409(tmp_path: Path) -> None:
    """Escalated, but its binding already released: no fresh attempt could spawn here,
    so the refusal points at the hub requeue instead of a ``202`` that never acts."""
    app, store = _app_with_requeue(tmp_path)
    _seed_escalated_chunk(store)
    store.record_release(chunk_id="ch_1", environment_id="e1", released_at=_NOW)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/requeues")

    _assert_refused(resp, CHUNK_NOT_REQUEUEABLE)
    assert "requeue it at the hub" in resp.json()["detail"]
    assert store.pending_requeue_chunk_ids() == set()


def test_requeue_after_an_ended_takeover_returns_202(tmp_path: Path) -> None:
    """The pasted-command flow: a takeover opened and ended over the escalated chunk."""
    app, store = _app_with_requeue(tmp_path)
    _seed_escalated_chunk(store)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
    )
    store.record_takeover_end(takeover_id="tko_1", ended_at=_NOW)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/requeues")

    assert resp.status_code == 202, resp.text
    assert "ch_1" in store.pending_requeue_chunk_ids()


def test_requeue_while_the_chunks_binding_is_released_is_409_naming_it(tmp_path: Path) -> None:
    app, store = _app_with_requeue(tmp_path)
    _seed_escalated_chunk(store)
    with connection_for_runner(store) as unit:
        store.record_binding_release(
            BindingRelease("ch_1", "route", 2, "ws", ("e1",), (1,), "incomplete-binding"),
            recorded_at=_NOW,
            transaction=unit,
        )

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/requeues")

    _assert_refused(resp, CHUNK_NOT_REQUEUEABLE)
    assert "is recovering or releasing its binding" in resp.json()["detail"]
    assert store.pending_requeue_chunk_ids() == set()


def _noted(store: SqlAlchemyRunnerStore) -> list[dict[str, object]]:
    return [json.loads(fact.payload) for fact in store.pending_outbound() if fact.kind == REQUEUE_NOTED]


def test_a_requeue_body_carries_its_note_to_the_hub_buffer(tmp_path: Path) -> None:
    app, store = _app_with_requeue(tmp_path)
    _seed_escalated_chunk(store)

    with runner_client(app) as client:
        resp = client.post("/api/chunks/ch_1/requeues", json={"note": "use the v2 schema"})

    assert resp.status_code == 202, resp.text
    assert resp.json() == {"chunk_id": "ch_1", "requeued": True}
    assert _noted(store) == [{"chunk_id": "ch_1", "note": "use the v2 schema", "at": "2026-07-17T13:00:00+00:00"}]


@pytest.mark.parametrize("body", [None, {}, {"note": None}, {"note": " "}], ids=["none", "empty", "null", "blank"])
def test_a_requeue_without_a_note_buffers_none(tmp_path: Path, body: dict[str, object] | None) -> None:
    app, store = _app_with_requeue(tmp_path)
    _seed_escalated_chunk(store)

    with runner_client(app) as client:
        resp = (
            client.post("/api/chunks/ch_1/requeues", json=body)
            if body is not None
            else client.post("/api/chunks/ch_1/requeues")
        )

    assert resp.status_code == 202, resp.text
    assert "ch_1" in store.pending_requeue_chunk_ids()
    assert _noted(store) == []
