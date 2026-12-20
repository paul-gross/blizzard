"""A closure, an answer wake's spawn and an identified spawn each commit their lease write and their transcript
segment change in one unit: a raise after the lease write leaves neither."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
    make_store,
    serving,
)
from tests.support.runner_mint import new_mint
from tests.support.spawn_records import record_spawn_in_unit
from tests.support.takeover_unit import record_ask_in_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import ANSWER_DELIVERED
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.hub.client import HubQuestion
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.dormant import DormantSession
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.loop.context import LoopConfig
from winter_fleet.runner.throttle.pause import RunnerBrakes
from winter_fleet.runner.transcripts.ledger import TranscriptSegmentState

_NOW = datetime(2026, 9, 18, 12, 0, 0, tzinfo=UTC)
_SESSION = SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a")
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


class _Injected(RuntimeError):
    """The failure a test injects after the unit's lease write."""


def _store(tmp_path: Path) -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_spawned_lease(store: SqlAlchemyRunnerStore) -> str:
    """A minted, spawned lease bound to its environment; answers its open segment."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=0,
                created_at=_NOW,
            )
        )
    )
    segment_id = record_spawn_in_unit(
        store, "lease_1", pid=100, process_start_time="start-100", session=_SESSION, spawned_at=_NOW
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    return segment_id


def _ctx(store: SqlAlchemyRunnerStore, hub: FakeHub | None = None, harness: FakeHarness | None = None) -> Any:
    return make_context(
        store,
        hub=hub or FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness or FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
        config=LoopConfig(
            runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, runner_dir="/tmp/runner-dir"
        ),
    )


def _fail_after(store: SqlAlchemyRunnerStore, monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    """``store.<method>`` runs, then raises — a failure inside the unit after its writes."""
    real = getattr(store, method)

    def failing(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        raise _Injected(method)

    monkeypatch.setattr(store, method, failing)


def _segments(store: SqlAlchemyRunnerStore) -> list[TranscriptSegmentState]:
    return store.transcript_segments_for_chunk("ch_1")


def _final_rows(store: SqlAlchemyRunnerStore) -> list[str]:
    return [row.segment_id for row in store.pending_transcript_outbound() if row.final]


# --- closure ---------------------------------------------------------------------------------------


def test_a_closure_finalizes_the_leases_open_segment_with_its_final_row(tmp_path: Path) -> None:
    store = _store(tmp_path)
    segment_id = _seed_spawned_lease(store)
    lease = store.active_lease("lease_1")
    assert lease is not None

    Attempt(_ctx(store), lease).close(LeaseClosureReason.RELEASED, _NOW)

    assert store.active_lease("lease_1") is None
    segment = store.transcript_segment(segment_id)
    assert segment is not None and segment.finalized_at is not None
    assert _final_rows(store) == [segment_id]


def test_a_closure_that_raises_after_its_lease_write_leaves_no_segment_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    segment_id = _seed_spawned_lease(store)
    lease = store.active_lease("lease_1")
    assert lease is not None
    before = _segments(store)
    _fail_after(store, monkeypatch, "finalize_transcript_segment")

    with pytest.raises(_Injected):
        Attempt(_ctx(store), lease).close(LeaseClosureReason.RELEASED, _NOW)

    assert store.active_lease("lease_1") is not None
    assert _segments(store) == before
    segment = store.transcript_segment(segment_id)
    assert segment is not None and segment.finalized_at is None
    assert _final_rows(store) == []


# --- answer wake (record_spawn) ---------------------------------------------------------------------


def _seed_parked(store: SqlAlchemyRunnerStore) -> str:
    segment_id = _seed_spawned_lease(store)
    record_ask_in_unit(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        question_id="qn_1",
        question="Q",
        options=[],
        session=_SESSION,
        asked_at=_NOW,
    )
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    return segment_id


def _answered_hub() -> FakeHub:
    hub = FakeHub()
    hub.questions["qn_1"] = HubQuestion(
        question_id="qn_1",
        chunk_id="ch_1",
        runner_id=FIXTURE_RUNNER_ID,
        epoch=1,
        question="Q",
        asked_at="t",
        answered=True,
        answer="rest",
        answered_by="alice",
        answered_at="t2",
    )
    return hub


def _answer_wake(store: SqlAlchemyRunnerStore) -> None:
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.resume_pid = 4321
    lease = store.active_lease("lease_1")
    park = store.open_park("lease_1")
    assert lease is not None and park is not None
    DormantSession(_ctx(store, hub=_answered_hub(), harness=harness), lease).on_answer(
        park, brakes=RunnerBrakes(local=False, hub=False)
    )


def test_an_answer_wake_carries_the_session_into_a_new_segment_with_the_park_resume(tmp_path: Path) -> None:
    store = _store(tmp_path)
    prior_id = _seed_parked(store)

    _answer_wake(store)

    prior = store.transcript_segment(prior_id)
    assert prior is not None and prior.finalized_at is not None
    opened = [s for s in _segments(store) if s.finalized_at is None]
    assert [(s.lease_id, s.generation, s.session) for s in opened] == [("lease_1", 2, _SESSION)]
    assert _final_rows(store) == [prior_id]
    assert store.open_park("lease_1") is None
    assert [f for f in store.pending_outbound() if f.kind == ANSWER_DELIVERED]


def test_an_answer_wake_that_raises_after_its_lease_write_leaves_no_segment_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    prior_id = _seed_parked(store)
    before = _segments(store)
    _fail_after(store, monkeypatch, "record_answer_resume")

    with pytest.raises(_Injected):
        _answer_wake(store)

    assert _segments(store) == before
    prior = store.transcript_segment(prior_id)
    assert prior is not None and prior.finalized_at is None
    assert _final_rows(store) == []
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 100
    assert store.open_park("lease_1") is not None
    assert not [f for f in store.pending_outbound() if f.kind == ANSWER_DELIVERED]


# --- identified spawn --------------------------------------------------------------------------------


def _fresh_spawn(store: SqlAlchemyRunnerStore) -> None:
    Spawner(_ctx(store)).spawn(
        "ch_1",
        make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "meets criteria")]),
        [AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")],
        via="test",
    )


def test_an_identified_spawn_opens_its_generations_segment(tmp_path: Path) -> None:
    store = _store(tmp_path)

    _fresh_spawn(store)

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session == _SESSION
    assert [(s.lease_id, s.generation, s.session, s.finalized_at) for s in _segments(store)] == [
        (lease.lease_id, 1, _SESSION, None)
    ]


def test_an_identified_spawn_that_raises_after_its_lease_write_leaves_no_segment_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    _fail_after(store, monkeypatch, "open_transcript_segment")

    with pytest.raises(_Injected):
        _fresh_spawn(store)

    assert _segments(store) == []
    assert store.pending_transcript_outbound() == []
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.session_id is None
