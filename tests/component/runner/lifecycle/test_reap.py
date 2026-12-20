"""REAP against a lease's frozen time limit: a live worker past it is reaped and its attempt spent,
whatever its heartbeat says; a held, unlimited, or braked lease stands."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from tests.support.paused import (
    _CHOICES,  # pyright: ignore[reportPrivateUsage]
    _NOW,  # pyright: ignore[reportPrivateUsage]
    _pause_locally,  # pyright: ignore[reportPrivateUsage]
    _running_chunk,  # pyright: ignore[reportPrivateUsage]
    _store,  # pyright: ignore[reportPrivateUsage]
)
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_ask_in_unit, record_takeover_in_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import ESCALATION_RECORDED, EVENT_RECORDED
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.loop.steps import Reap

_LIMIT = 30
_PAST = _NOW + timedelta(seconds=_LIMIT + 1)
_NEXT = WorkerHandle(session_id="sess-b", pid=202, process_start_time="start-202", pgid=202)


def _seed(store: SqlAlchemyRunnerStore, *, limit: int | None = _LIMIT, retries_max: int = 1) -> None:
    """A live build worker minted at ``_NOW`` under ``limit``, its heartbeat fresh at ``_PAST``."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=retries_max,
                time_limit_seconds=limit,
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
        pgid=100,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    store.record_heartbeat(lease_id="lease_1", beat_at=_PAST)


def _reap(store: SqlAlchemyRunnerStore, *, at: datetime = _PAST, paused: bool = False) -> FakeProbe:
    hub = FakeHub()
    hub.chunks["ch_1"] = replace(_running_chunk("ch_1"), route_id="route_1")
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "build", node_id="nd_build", choices=_CHOICES, epoch=1, time_limit_seconds=_LIMIT
    )
    probe = FakeProbe(alive={(100, "start-100")})
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_NEXT, verdict="pass"),
        probe=probe,
        clock=FixedClock(at),
    )
    _pause_locally(store, ctx, paused=paused)
    Reap(ctx).run()
    return probe


def _payloads(store: SqlAlchemyRunnerStore, kind: str) -> list[dict[str, Any]]:
    return [json.loads(fact.payload) for fact in store.pending_outbound() if fact.kind == kind]


def test_a_fresh_worker_past_its_limit_is_reaped_on_the_first_tick_and_retried(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed(store)

    _reap(store)

    assert store.active_lease("lease_1") is None
    retry = store.active_lease_for_chunk("ch_1")
    assert retry is not None and retry.lease_id != "lease_1" and retry.time_limit_seconds == _LIMIT
    assert store.attempt_count("ch_1", "nd_build") == 2
    (failed,) = _payloads(store, EVENT_RECORDED)
    assert failed["message"] == "attempt failed, retrying — reaped (via time limit) — time limit 30 s"
    assert failed["detail"]["via"] == "time limit"
    assert failed["detail"]["note"] == "time limit 30 s"


def test_the_last_attempt_past_its_limit_escalates_naming_the_limit(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed(store, retries_max=0)

    _reap(store)

    assert store.active_lease_for_chunk("ch_1") is None
    (escalation,) = _payloads(store, ESCALATION_RECORDED)
    assert escalation["cause"] == "retries-exhausted"
    assert escalation["detail"] == "retries 0 of 0 used; last failure: reaped (via time limit); time limit 30 s"


def test_a_taken_over_lease_past_its_limit_stands(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed(store)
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

    _reap(store)

    assert store.active_lease("lease_1") is not None


def test_a_parked_lease_past_its_limit_stands(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed(store)
    record_ask_in_unit(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        question_id="qn_1",
        question="Q",
        options=[],
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        asked_at=_NOW,
    )
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    _reap(store)

    assert store.active_lease("lease_1") is not None


def test_a_lease_with_no_limit_stands_at_any_age(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed(store, limit=None)
    later = _NOW + timedelta(days=30)
    store.record_heartbeat(lease_id="lease_1", beat_at=later)

    _reap(store, at=later)

    assert store.active_lease("lease_1") is not None
    assert _payloads(store, EVENT_RECORDED) == []


def test_the_runners_own_brake_defers_the_reap(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed(store)

    probe = _reap(store, paused=True)

    assert probe.killed == []
    assert store.active_lease("lease_1") is not None
    assert store.attempt_count("ch_1", "nd_build") == 1
    assert _payloads(store, EVENT_RECORDED) == []
