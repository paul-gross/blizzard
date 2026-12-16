"""``blizzard runner takeover`` — the domain service + loop-guard (component tier).

Drives ``TakeoverService`` against a real tmp store with fakes at the seams: the three
parked shapes each open cleanly with no force; a live worker attempt refuses without
``--force`` and is superseded (fact, kill, fence, no retry/escalation) with it. A
second slice drives REAP/ADVANCE against an open takeover."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Executor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from blizzard.foundation.chunk_status import ChunkStatus
from blizzard.foundation.clock import FixedClock
from blizzard.foundation.fact_kinds import LEASE_MINTED
from blizzard.foundation.harness_telemetry_outcome import HarnessTelemetryOutcome
from blizzard.foundation.node_steps import SessionMode
from blizzard.foundation.tokens import TokenHash
from blizzard.runner.api.chunk_scope import takeover_close_scope
from blizzard.runner.environments.provider import AcquiredEnvironment
from blizzard.runner.environments.recovery import BindingRecovery, BindingRelease
from blizzard.runner.environments.workspaces import WorkspaceEntry, WorkspaceRegistry
from blizzard.runner.harness.adapter import IHarnessAdapter, WorkerHandle
from blizzard.runner.harness.claude_code.adapter import ClaudeCodeAdapter
from blizzard.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from blizzard.runner.harness.harness_telemetry_plan import HarnessTelemetryPlan
from blizzard.runner.harness.identity import SessionReference
from blizzard.runner.harness.internal.process_launcher import ProcessLauncher
from blizzard.runner.harness.registry import HarnessBinding, HarnessRegistry
from blizzard.runner.leases.asks import AskDuringRecovery, AskOnClosedLease, AskService
from blizzard.runner.leases.closure import SHELL_QUARANTINED
from blizzard.runner.leases.model import NewLease
from blizzard.runner.leases.worker_lease import WorkerLease
from blizzard.runner.lifecycle.recovery_admission import recovery_admissible
from blizzard.runner.lifecycle.session import SessionResolver
from blizzard.runner.lifecycle.spawn import Spawner
from blizzard.runner.lifecycle.takeover import (
    ChunkNotTakeable,
    LiveWorkerConflict,
    SubmissionPending,
    TakeoverCloseScope,
    TakeoverEndedElsewhere,
    TakeoverNotFound,
    TakeoverOpenScope,
    TakeoverRecovery,
    TakeoverService,
)
from blizzard.runner.loop.steps import Advance, Fill, Pull, Reap, Resume
from blizzard.runner.node_steps.chunk_state import ChunkState
from blizzard.runner.process.child_env import AllowlistedEnv
from blizzard.runner.store.internal import transactions
from blizzard.runner.store.schema import lease_tokens
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.transactions import runner_lock
from tests.support import scaffolding as support
from tests.support.child_launch import CHILDREN, version_probe
from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from tests.support.runner_units import bound_runner_id
from tests.support.takeover_unit import (
    connection_for_runner,
    held_reads,
    record_ask_in_unit,
    record_requeue_in_unit,
    record_takeover_in_unit,
)

_NOW = datetime(2026, 7, 17, 12, 0, 0, tzinfo=UTC)
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _service(
    store: SqlAlchemyRunnerStore,
    *,
    clock: FixedClock | None = None,
    harness: IHarnessAdapter | None = None,
    probe: FakeProbe | None = None,
    workspace_root: str = "",
    workspaces: WorkspaceRegistry | None = None,
    before_unit: Callable[[], None] = lambda: None,
) -> TakeoverService:
    def harnesses(_lease_id: str) -> HarnessRegistry:
        # Resolved after admission and before the open's unit, so ``before_unit`` lands between the two.
        before_unit()
        adapter = harness or FakeHarness(handle=_HANDLE, verdict=None)
        return HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=adapter)})

    return TakeoverService(
        clock or FixedClock(_NOW),
        probe or FakeProbe(),
        takeover=store,
        held=held_reads(store),
        transactions=store,
        runner_id=bound_runner_id(store),
        elicitations=store,
        local_api_url="http://127.0.0.1:8431",
        workspaces=workspaces or single_workspace(FakeProvider({}), spawn_root=workspace_root),
        harnesses_for_lease=harnesses,
    )


def _two_workspace_service(store: SqlAlchemyRunnerStore):
    return _service(
        store,
        workspaces=WorkspaceRegistry(
            [
                WorkspaceEntry("ws_a", FakeProvider({}), spawn_root="/root-a"),
                WorkspaceEntry("ws_b", FakeProvider({}), spawn_root="/root-b"),
            ]
        ),
    )


def _seed_lease(
    store: SqlAlchemyRunnerStore,
    *,
    chunk: str = "ch_1",
    lease: str = "lease_1",
    node_id: str = "nd_build",
    node_name: str = "build",
    epoch: int = 1,
    pid: int = 100,
    session: str = "sess-a",
    session_name: str | None = None,
    resolved_model: str | None = None,
    resolved_effort: str | None = None,
) -> None:
    """A build lease, spawned and bound — the shape every scenario below starts from.

    The session stamps default to unset, i.e. the pre-#144 shape: every
    scenario that says nothing about them asserts today's bare resume command."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease,
                chunk_id=chunk,
                graph_id="gr_1",
                node_id=node_id,
                node_name=node_name,
                epoch=epoch,
                retries_max=2,
                session_name=session_name,
                resolved_model=resolved_model,
                resolved_effort=resolved_effort,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        lease,
        pid=pid,
        process_start_time=f"start-{pid}",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, session),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id=chunk, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def _open_scope(store: SqlAlchemyRunnerStore, chunk_id: str = "ch_1") -> TakeoverOpenScope:
    """The edge resolution `chunk_scope.takeover_open_scope` performs in production."""
    return TakeoverOpenScope(
        chunk_id=chunk_id,
        open_takeover=store.open_takeover_for_chunk(chunk_id),
        bindings=store.bindings_for_chunk(chunk_id),
        active_lease=store.active_lease_for_chunk(chunk_id),
        latest_lease_with_session=store.latest_lease_with_session_for_chunk(chunk_id),
        latest_epoch=store.latest_epoch(chunk_id),
        active_parked=_active_in(store, chunk_id, store.parked_lease_ids()),
        submission_pending=_active_in(store, chunk_id, store.pending_submission_lease_ids()),
        workspace_id=newest.workspace_id if (newest := store.newest_binding_for_chunk(chunk_id)) else None,
        binding_ids=store.held_binding_ids(chunk_id),
    )


def _close_scope(store: SqlAlchemyRunnerStore, takeover_id: str, chunk_id: str = "ch_1") -> TakeoverCloseScope:
    """The edge resolution `chunk_scope.takeover_close_scope` performs in production."""
    return takeover_close_scope(chunk_id, takeover_id, store)


def _worker(store: SqlAlchemyRunnerStore) -> WorkerLease:
    lease = store.active_lease("lease_1")
    assert lease is not None
    return WorkerLease(lease=lease, active=True)


def _ask(store: SqlAlchemyRunnerStore, worker: WorkerLease) -> str:
    return AskService(store, store, store, bound_runner_id(store), FixedClock(_NOW)).record_ask(
        worker, question="?", options=[]
    )


def test_ask_waiting_on_recovery_admission_is_refused(tmp_path: Path, spawn_executor: Executor) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    started = threading.Event()

    def ask() -> None:
        started.set()
        _ask(store, _worker(store))

    intent = BindingRecovery("ch_1", "lease_1", "route", 2, "ws1", ("other",), store.held_binding_ids("ch_1"))
    with connection_for_runner(store) as unit:
        future = spawn_executor.submit(ask)
        assert started.wait(5)
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=unit)
    with pytest.raises(AskDuringRecovery):
        future.result(timeout=5)
    assert store.open_asks() == []


def test_ask_preceding_admission_is_seen_under_the_runner_lock(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    record_ask_in_unit(
        store, lease_id="lease_1", chunk_id="ch_1", question_id="q", question="?", options=[], asked_at=_NOW
    )
    lease = store.active_lease("lease_1")
    assert lease is not None
    with connection_for_runner(store) as unit:
        assert not recovery_admissible(store.hold_facts("ch_1", transaction=unit), lease)


def test_requeue_preceding_admission_is_seen_under_the_runner_lock(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    record_requeue_in_unit(store, chunk_id="ch_1", at=_NOW)
    lease = store.active_lease("lease_1")
    assert lease is not None
    with connection_for_runner(store) as unit:
        assert not recovery_admissible(store.hold_facts("ch_1", transaction=unit), lease)


def test_ask_authorized_before_lease_closes_is_refused_at_write(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    worker = _worker(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="released", closed_at=_NOW)
    with pytest.raises(AskOnClosedLease):
        _ask(store, worker)
    assert store.open_asks() == []


def test_stale_takeover_scope_cannot_open_after_binding_rebound(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    scope = _open_scope(store)
    store.record_release(chunk_id="ch_1", environment_id="e1", released_at=_NOW)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    with pytest.raises(ChunkNotTakeable):
        _two_workspace_service(store).open(scope, force=False)


def test_stale_takeover_scope_cannot_open_after_requeue(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    stale = _open_scope(store)
    record_requeue_in_unit(store, chunk_id="ch_1", at=_NOW)
    with pytest.raises(ChunkNotTakeable):
        _two_workspace_service(store).open(stale, force=False)


def _locked_leases(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The leases each later unit locks, in the order the units graduate."""
    locked: list[list[str]] = []
    lock = transactions.lock_leases

    def recording(conn: sa.Connection, store: RunnerStoreConnections, lease_ids: Sequence[str]) -> None:
        locked.append(list(lease_ids))
        lock(conn, store, lease_ids)

    monkeypatch.setattr(transactions, "lock_leases", recording)
    return locked


def test_the_takeover_unit_locks_the_reference_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    scope = _open_scope(store)
    locked = _locked_leases(monkeypatch)
    _service(store).open(scope, force=False)
    assert locked == [["lease_1"]]


def test_the_ask_unit_locks_its_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    worker = _worker(store)
    locked = _locked_leases(monkeypatch)
    _ask(store, worker)
    assert locked == [["lease_1"]]


@pytest.mark.parametrize("remint", [False, True], ids=["closure", "closure-and-mint"])
def test_a_lease_change_between_admission_and_the_unit_refuses_the_open_and_writes_nothing(
    tmp_path: Path, remint: bool
) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    scope = _open_scope(store)
    written: list[int] = []

    def change_the_lease() -> None:
        store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="released", closed_at=_NOW)
        if remint:
            store.record_mint(new_mint(NewLease("lease_2", "ch_1", "gr_1", "nd_build", "build", 2, 2, _NOW)))
            session = SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-b")
            store.record_spawn("lease_2", pid=200, process_start_time="start-200", session=session, spawned_at=_NOW)
        written.append(len(store.pending_outbound()))

    with pytest.raises(ChunkNotTakeable):
        _service(store, before_unit=change_the_lease).open(scope, force=True)
    assert store.open_takeovers() == []
    assert [len(store.pending_outbound())] == written
    assert store.connections.all(store.connections.select(lease_tokens)) == []


def test_takeover_refuses_a_shell_quarantined_chunk_and_records_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_closure(
        lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason=SHELL_QUARANTINED, closed_at=_NOW
    )
    with pytest.raises(ChunkNotTakeable, match="quarantined"):
        _two_workspace_service(store).open(_open_scope(store), force=False)
    assert store.open_takeover_for_chunk("ch_1") is None


def test_takeover_refuses_pending_lease_less_release(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    scope = _open_scope(store)
    intent = BindingRelease("ch_1", "route", 2, "ws1", ("e1",), store.held_binding_ids("ch_1"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    with pytest.raises(ChunkNotTakeable):
        _two_workspace_service(store).open(scope, force=False)


# The three parked shapes — happy path, no force
# --------------------------------------------------------------------------- #


def test_takeover_resumes_from_the_spawn_root_of_the_workspace_the_chunk_is_bound_in(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    opened = _two_workspace_service(store).open(replace(_open_scope(store), workspace_id="ws_b"), force=False)

    assert opened.command == "cd /root-b && claude --resume sess-a"


@pytest.mark.parametrize(("workspace_root", "expected_cwd"), [("/ws", "/ws"), ("", "/ws/e1")])
def test_takeover_opens_over_an_ask_parked_chunk(tmp_path: Path, workspace_root: str, expected_cwd: str) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    opened = _service(store, workspace_root=workspace_root).open(_open_scope(store), force=False)

    # The command resumes from the session's own spawn cwd, where a directory-scoped harness finds it.
    assert opened.command == f"cd {expected_cwd} && claude --resume sess-a"
    assert opened.workdir == "/ws/e1"  # the environment; the command itself cds into the spawn cwd
    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.takeover_id == opened.takeover_id
    assert record.lease_id == "lease_1"
    assert record.session_id == "sess-a"
    assert record.fence_epoch is None  # nothing live to fence
    assert "ch_1" in store.open_takeover_chunk_ids()
    assert [f.kind for f in store.pending_outbound()] == [
        LEASE_MINTED
    ]  # no fence bump enqueued — a dormant lease needs none


def test_a_takeover_session_may_ask_on_the_still_active_parked_lease(tmp_path: Path) -> None:
    """The takeover's session asks against the active lease it resumed, still parked on its
    earlier question: accepted, and it is the lease's newest unforwarded ask."""
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    _service(store).open(_open_scope(store), force=False)
    lease = store.active_lease("lease_1")
    assert lease is not None

    question_id = AskService(store, store, store, bound_runner_id(store), FixedClock(_NOW)).record_ask(
        WorkerLease(lease=lease, active=True), question="which way?", options=[]
    )

    ask = store.unforwarded_ask("lease_1")
    assert ask is not None
    assert ask.question_id == question_id


def test_takeover_opens_over_a_needs_human_chunk(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW)

    opened = _service(store).open(_open_scope(store), force=False)

    assert opened.command == "cd /ws/e1 && claude --resume sess-a"
    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.lease_id == "lease_1"  # the closed escalated lease, recovered via latest_lease_with_session
    assert record.fence_epoch is None


def test_takeover_after_a_node_entry_escalation_resolves_the_prior_session(tmp_path: Path) -> None:
    """A plain resume's owner unresolvable at node entry (`Spawner.enter_node`) mints a
    session-less lease newer than the prior session it could not resume. Once the owner is
    restored, a takeover must still resolve against that prior session, not the empty mint."""
    store = _store(tmp_path)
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
        "lease_1", pid=1, process_start_time="t1", session=SessionReference("foreign", "sess-old"), spawned_at=_NOW
    )
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="transitioned", closed_at=_NOW)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")

    default = FakeHarness(handle=_HANDLE, verdict="pass")
    unresolved = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=default, transcript_source=default.transcript_source())}
    )
    hub = FakeHub()
    envelope = make_envelope(
        "ch_1",
        "verify",
        node_id="nd_verify",
        choices=[("pass", "meets criteria"), ("fail", "does not")],
        session=SessionMode.RESUME,
        session_source="build",  # a targeted, un-pooled resume — no `session_name`
    )
    hub.envelopes["ch_1"] = envelope
    now2 = _NOW + timedelta(minutes=5)  # strictly after the prior session's own mint
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=default,
        probe=FakeProbe(),
        clock=FixedClock(now2),
    )
    ctx = replace(
        ctx, harnesses=unresolved, sessions=SessionResolver(leases=store, harnesses=unresolved, transcripts_wired=True)
    )

    Spawner(ctx).enter_node(
        "ch_1", envelope, [AcquiredEnvironment("e1", "/ws/e1")], via="test"
    )  # `foreign` unresolvable

    assert store.active_lease_for_chunk("ch_1") is None
    assert len([e for e in store.open_escalations() if e.chunk_id == "ch_1"]) == 1

    # The owner is restored.
    resolved = HarnessRegistry(
        {
            CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
            "foreign": HarnessBinding(adapter=default, transcript_source=default.transcript_source()),
        }
    )
    service = TakeoverService(
        FixedClock(_NOW),
        FakeProbe(),
        takeover=store,
        held=held_reads(store),
        transactions=store,
        runner_id=bound_runner_id(store),
        elicitations=store,
        local_api_url="http://127.0.0.1:8431",
        harnesses_for_lease=lambda _lease_id: resolved,
        workspaces=single_workspace(FakeProvider({})),
    )

    opened = service.open(_open_scope(store), force=False)

    assert opened.command == "cd /ws/e1 && claude --resume sess-old"
    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.lease_id == "lease_1"
    assert record.session_id == "sess-old"
    # The session-less mint sits above the reference lease; the takeover still holds its epoch.
    assert (record.reference_epoch, record.hold_epoch) == (1, 2)
    assert record.holds("ch_1", 2)


def test_takeover_opens_over_a_gate_parked_chunk(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="parked", closed_at=_NOW)

    opened = _service(store).open(_open_scope(store), force=False)

    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.lease_id == "lease_1"
    assert opened.workdir == "/ws/e1"


def test_takeover_refuses_a_chunk_with_no_held_binding(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with pytest.raises(ChunkNotTakeable):
        _service(store).open(_open_scope(store, "ch_missing"), force=False)


def test_takeover_refuses_a_second_open_takeover(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    service = _service(store)
    service.open(_open_scope(store), force=False)

    with pytest.raises(ChunkNotTakeable):
        service.open(_open_scope(store), force=False)


def test_a_second_open_that_passed_admission_waits_for_the_first_and_is_refused(tmp_path: Path) -> None:
    """Both opens resolved their scope before either wrote, so admission alone sees no open takeover; the second, run
    on another thread against a unit holding the runner's lock, must block on it and refuse once the first commits."""
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    stale_scope = _open_scope(store)
    outbound_before = store.pending_outbound()
    outcome: list[BaseException | None] = []
    started = threading.Event()

    def open_second() -> None:
        started.set()
        try:
            _service(store).open(stale_scope, force=False)
            outcome.append(None)
        except BaseException as exc:
            outcome.append(exc)

    with store.begin() as unit:
        locked = unit.lock_set(keys=[runner_lock(bound_runner_id(store))])
        thread = threading.Thread(target=open_second)
        thread.start()
        started.wait()
        thread.join(timeout=0.5)
        assert thread.is_alive(), "the second open ran through a unit holding the runner's lock"
        store.record_takeover(
            transaction=locked,
            takeover_id="tko_first",
            chunk_id="ch_1",
            lease_id="lease_1",
            workdir="/ws/e1",
            fence_epoch=None,
            opened_at=_NOW,
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
            entered_at=_NOW,
        )
        store.record_lease_token("lease_1", "a" * 64, _NOW, transaction=locked)
    thread.join(timeout=10)

    assert not thread.is_alive()
    assert len(outcome) == 1 and isinstance(outcome[0], ChunkNotTakeable)
    assert [t.takeover_id for t in store.open_takeovers()] == ["tko_first"]
    assert store.pending_outbound() == outbound_before


# A live worker attempt — 409 without force, superseded with it
# --------------------------------------------------------------------------- #


def test_forced_takeover_skips_the_kill_when_the_recorded_pid_was_reused(tmp_path: Path) -> None:
    """The same pid/pgid-reuse hazard `Attempt._kill_process` guards against: a LIVE pid
    whose start time no longer matches the recorded one is not this lease's worker any
    more, and a bare, unchecked kill would hit whoever the OS gave that pid to instead."""
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    # pid 100 is alive, but under a DIFFERENT start time — the OS recycled it.
    probe = FakeProbe(alive={(100, "some-other-processes-start-time")})

    opened = _service(store, probe=probe).open(_open_scope(store), force=True)

    assert probe.killed == []
    assert probe.killed_groups == []
    # The takeover still opens and hands back a usable command regardless of the skip.
    assert opened.command == "cd /ws/e1 && claude --resume sess-a"


def test_forced_takeover_group_kills_the_worker_when_a_pgid_is_recorded(tmp_path: Path) -> None:
    """A live worker with a durable recorded pgid is killed by GROUP, never by bare
    pid — the same preference `Attempt._kill_process` applies, reached here through the
    same shared, liveness-checked helper."""
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    store.record_spawn(  # this generation's own group is durable
        "lease_1",
        pid=100,
        process_start_time="start-100",
        pgid=100,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    probe = FakeProbe(alive={(100, "start-100")})

    _service(store, probe=probe).open(_open_scope(store), force=True)

    assert probe.killed_groups == [100]
    assert probe.killed == []  # the group kill covers it — no redundant bare-pid kill


def test_takeover_refuses_a_live_worker_without_force(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)  # active, not parked — a live attempt

    with pytest.raises(LiveWorkerConflict):
        _service(store).open(_open_scope(store), force=False)

    # Refusing must not touch anything: no takeover fact, no kill, no fence.
    assert store.open_takeover_for_chunk("ch_1") is None
    assert [f.kind for f in store.pending_outbound()] == [LEASE_MINTED]


def test_forced_takeover_orders_fact_before_kill_fences_the_epoch_and_consumes_no_retry(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store, pid=100)

    class _OrderingProbe(FakeProbe):
        """Records whether the takeover fact was already durable at kill time."""

        def __init__(self) -> None:
            super().__init__(alive={(100, "start-100")})
            self.fact_open_at_kill: bool | None = None

        def kill(self, pid: int) -> None:
            self.fact_open_at_kill = store.open_takeover_for_chunk("ch_1") is not None
            super().kill(pid)

    probe = _OrderingProbe()
    opened = _service(store, probe=probe).open(_open_scope(store), force=True)

    # Fact-before-kill (bzh:crash-point-registry): the fact was already durable the
    # instant the kill ran.
    assert probe.fact_open_at_kill is True
    assert probe.killed == [100]

    # The command is still returned, over the live worker's own session.
    assert opened.command == "cd /ws/e1 && claude --resume sess-a"

    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.fence_epoch == 2  # latest_epoch (1) + 1 — the fence bump

    # The fence rides the outbound buffer as an ordinary lease.minted fact, so a late
    # completion from the killed worker's session lands on a stale epoch.
    pending = store.pending_outbound()
    assert [f.kind for f in pending] == [LEASE_MINTED, LEASE_MINTED]
    assert '"epoch": 1' in pending[0].payload
    assert '"epoch": 2' in pending[1].payload

    # latest_epoch is now fenced past the killed attempt, even though no local lease
    # was minted for it — a later real spawn would not reuse epoch 2.
    assert store.latest_epoch("ch_1") == 2

    # No retry consumed: attempt_count only counts lease_context rows written at mint,
    # and the takeover writes none.
    assert store.attempt_count("ch_1", "nd_build") == 1

    # No escalation recorded: a live worker attempt under takeover is superseded, not
    # failed, so the lease is not closed at all.
    assert store.open_escalations() == []
    assert store.active_lease("lease_1") is not None


def test_forced_takeover_refuses_a_lease_with_a_pending_submission(tmp_path: Path) -> None:
    """The worker exited with its completion already buffered but the lease still
    ``live``; a fence minted now would arrive behind PULL's strict FIFO, too late to
    matter, so ``--force`` must refuse instead."""
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    store.enqueue_outbound(
        kind="completion.submitted", chunk_id="ch_1", lease_id="lease_1", payload="{}", created_at=_NOW
    )

    with pytest.raises(SubmissionPending):
        _service(store).open(_open_scope(store), force=True)

    # Refusing must not touch anything: no takeover fact, no kill, no fresh fence
    # enqueued — the buffer holds only the pre-existing completion.
    assert store.open_takeover_for_chunk("ch_1") is None
    pending = store.pending_outbound()
    assert [f.kind for f in pending] == [LEASE_MINTED, "completion.submitted"]


def test_takeover_close_marks_it_ended(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    service = _service(store)
    opened = service.open(_open_scope(store), force=False)

    service.close(_close_scope(store, opened.takeover_id), opened.takeover_id)

    assert store.open_takeover_for_chunk("ch_1") is None
    assert "ch_1" not in store.open_takeover_chunk_ids()


def test_takeover_close_of_an_id_never_opened_while_another_holds_the_chunk_is_not_found(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    service = _service(store)
    service.open(_open_scope(store), force=False)

    with pytest.raises(TakeoverNotFound):
        service.close(_close_scope(store, "tko_bogus"), "tko_bogus")


def test_takeover_close_of_an_ended_one_while_another_holds_the_chunk_is_ended_elsewhere(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    service = _service(store)
    first = service.open(_open_scope(store), force=False)
    service.close(_close_scope(store, first.takeover_id), first.takeover_id)
    second = service.open(_open_scope(store), force=False)

    with pytest.raises(TakeoverEndedElsewhere):
        service.close(_close_scope(store, first.takeover_id), first.takeover_id)
    held = store.open_takeover_for_chunk("ch_1")
    assert held is not None and held.takeover_id == second.takeover_id


def test_takeover_close_of_another_chunks_takeover_while_one_holds_the_chunk_is_not_found(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    _seed_lease(store, chunk="ch_2", lease="lease_2", pid=101, session="sess-b")
    store.record_park(lease_id="lease_2", chunk_id="ch_2", question_id="qn_2", parked_at=_NOW)
    service = _service(store)
    other = service.open(_open_scope(store, "ch_2"), force=False)
    service.close(_close_scope(store, other.takeover_id, "ch_2"), other.takeover_id)
    service.open(_open_scope(store), force=False)

    with pytest.raises(TakeoverNotFound):
        service.close(_close_scope(store, other.takeover_id), other.takeover_id)


def test_takeover_close_is_idempotent_once_already_ended(tmp_path: Path) -> None:
    """Ending an already-ended takeover is the desired state, not an error —
    the shape the CLI's own end-PATCH ``finally`` needs when ``Pull`` closes it first."""
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    service = _service(store)
    opened = service.open(_open_scope(store), force=False)
    service.close(_close_scope(store, opened.takeover_id), opened.takeover_id)

    service.close(_close_scope(store, opened.takeover_id), opened.takeover_id)  # does not raise


def test_takeover_close_with_no_takeover_ever_opened_is_a_no_op(tmp_path: Path) -> None:
    store = _store(tmp_path)
    service = _service(store)

    service.close(_close_scope(store, "tko_bogus"), "tko_bogus")  # does not raise


# The loop guard — REAP/ADVANCE skip a chunk under an open takeover
# --------------------------------------------------------------------------- #


def test_reap_skips_a_stalled_worker_under_an_open_takeover(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    # A forced takeover already killed pid 100 and fenced the chunk — this mirrors that
    # end state without going through the API, isolating REAP's own guard.
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id="lease_1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=2,
        opened_at=_NOW,
    )
    probe = FakeProbe(alive=set())  # pid already dead
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict=None)
    clock = FixedClock(_NOW + HUNG_AFTER * 2)  # long stale, would ordinarily reap
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=probe, clock=clock)

    Reap(ctx).run()

    # Untouched: no closure recorded, no fresh mint, no kill attempted a second time.
    assert store.active_lease("lease_1") is not None
    assert probe.killed == []
    assert store.attempt_count("ch_1", "nd_build") == 1


def test_reap_reaps_a_fresh_lease_minted_above_a_stale_takeovers_reference(tmp_path: Path) -> None:
    """A takeover holds its reference lease and anything up to its fence, not the chunk forever:
    a lease a later re-claim minted above both is the loop's again."""
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="released", closed_at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id="lease_1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=2,
        opened_at=_NOW,
    )
    _seed_lease(store, lease="lease_2", epoch=3, pid=200, session="sess-b")
    probe = FakeProbe(alive={(200, "start-200")})
    clock = FixedClock(_NOW + HUNG_AFTER * 2)  # long stale
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(chunk_id="ch_1", status=ChunkStatus.RUNNING, latest_epoch=3, route_runner_id="r1")
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")], epoch=3)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict=None),
        probe=probe,
        clock=clock,
    )

    Reap(ctx).run()

    assert store.active_lease("lease_2") is None  # reaped like any stalled worker


def test_advance_skips_judgement_and_the_held_chunk_poll_under_an_open_takeover(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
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
    probe = FakeProbe(alive=set())  # exited — would ordinarily be judged
    hub = FakeHub()
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=probe, clock=FixedClock(_NOW))

    Advance(ctx).run()

    assert harness.judged == []  # never resumed to elicit a verdict
    assert [f.kind for f in store.pending_outbound()] == [LEASE_MINTED]  # no completion buffered
    assert store.active_lease("lease_1") is not None  # left exactly as it was


def test_advance_releases_a_done_held_chunk_under_an_open_takeover(tmp_path: Path) -> None:
    store = _store(tmp_path)
    # A gate-parked chunk: a held binding, no active lease (its lease already closed
    # "parked"), and an open takeover over it.
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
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
    hub = FakeHub()
    # Scripted DONE: an open takeover suppresses only the session-starting moves, so an ended
    # chunk still gives its binding back.
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.DONE,
        latest_epoch=1,
    )
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=FakeHarness(handle=_HANDLE, verdict=None),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
    )

    Advance(ctx).run()

    assert provider.released == ["e1"]
    assert store.held_environment_ids() == []


# `InterruptedClaims.reconcile`'s deliberate absence of an open-takeover skip.
# --------------------------------------------------------------------------- #


def test_fill_reclaims_a_park_the_hub_superseded_even_under_an_open_takeover(tmp_path: Path) -> None:
    """A hub-side park-supersede reaches this reconcile arm and reclaims into a fresh
    attempt at the held binding, deliberately, even while an open takeover still stands
    over the chunk — the park's own guarantee does not outlive the park itself."""
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW)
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
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(chunk_id="ch_1", status=ChunkStatus.READY, latest_epoch=1, environments_wanted=1)
    env = make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])
    hub.claim_outcome = claimed_outcome("ch_1", env)
    hub.queue = []  # nothing new to fill — only the interrupted-claim reclaim should act
    harness = FakeHarness(handle=_HANDLE, verdict=None)
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Fill(ctx).run()

    assert len(hub.claims) == 1  # reclaimed rather than skipped
    assert len(harness.spawns) == 1
    assert store.active_lease_for_chunk("ch_1") is not None


def _force_taken_over(store: SqlAlchemyRunnerStore):
    """An open forced takeover over an active lease, reached through the service's own verb."""
    probe = FakeProbe(alive={(100, "start-100")})
    _seed_lease(store, pid=100)
    _service(store, probe=probe).open(_open_scope(store), force=True)
    assert store.open_takeover_for_chunk("ch_1") is not None
    return probe


def test_pull_releases_the_environments_of_a_force_taken_chunk_the_hub_detached(tmp_path: Path) -> None:
    """Detach reconciliation takes no takeover skip: the route is gone, so the person's chunk is released."""
    store = _store(tmp_path)
    probe = _force_taken_over(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(chunk_id="ch_1", status=ChunkStatus.READY, latest_epoch=2, route_runner_id=None)
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store, hub=hub, provider=provider, harness=FakeHarness(handle=_HANDLE, verdict=None), probe=probe
    )

    Pull(ctx).run()

    assert provider.released == ["e1"]
    assert store.active_lease("lease_1") is None


def test_resume_spawns_no_attempt_on_a_lease_a_force_taken_chunk_still_holds(tmp_path: Path) -> None:
    """A resume intent waits for the takeover to end rather than resuming a session a person holds."""
    store = _store(tmp_path)
    probe = _force_taken_over(store)
    store.record_resume_intent(lease_id="lease_1", marked_at=_NOW)
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(chunk_id="ch_1", status=ChunkStatus.RUNNING, latest_epoch=1, route_runner_id="r1")
    harness = FakeHarness(handle=_HANDLE, verdict=None)
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    Resume(ctx).run()

    assert harness.spawns == []
    assert harness.resumed == []
    assert store.resume_intent_lease_ids() == {"lease_1"}  # the intent waits for the takeover to end
    assert store.active_lease("lease_1") is not None
    assert store.attempt_count("ch_1", "nd_build") == 1


# The takeover reads the session's stamps.
# --------------------------------------------------------------------------- #


def test_takeover_composes_its_command_from_the_sessions_own_stamps(tmp_path: Path) -> None:
    """A read, not a re-resolution: the operator continues under the session's
    recorded model and effort rather than the runner's current defaults."""
    store = _store(tmp_path)
    _seed_lease(store, session_name="code", resolved_model="opus", resolved_effort="high")
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    opened = _service(store).open(_open_scope(store), force=False)

    assert opened.command == "cd /ws/e1 && claude --resume sess-a --model opus --effort high"
    # And it names WHICH lineage is being taken over, not just an opaque session id.
    assert opened.session_name == "code"


def test_takeover_of_a_session_predating_the_stamps_renders_the_bare_command(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)  # no stamps — *unknown*
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    opened = _service(store).open(_open_scope(store), force=False)

    assert opened.command == "cd /ws/e1 && claude --resume sess-a"
    assert opened.session_name is None


def test_takeover_carries_the_lease_identity_env_and_reminting_its_token(tmp_path: Path) -> None:
    """The taken-over session's worker identity: ``--resume`` inherits no
    spawn env, so the takeover carries it — with a freshly re-minted capability token,
    invalidating the prior one, and never baked into the printable command."""
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    store.record_lease_token("lease_1", "prior-token-hash", _NOW)  # the spawn's original mint

    opened = _service(store).open(_open_scope(store), force=False)

    assert opened.env["BLIZZARD_CHUNK_ID"] == "ch_1"
    assert opened.env["BLIZZARD_LEASE_ID"] == "lease_1"
    assert opened.env["BLIZZARD_SESSION_ID"] == "sess-a"
    assert opened.env["BLIZZARD_ENV_IDS"] == "e1"
    assert opened.env["BLIZZARD_ENV_WORKDIRS"] == "/ws/e1"
    assert opened.env["BLIZZARD_RUNNER_URL"] == "http://127.0.0.1:8431"
    token = opened.env["BLIZZARD_LEASE_TOKEN"]
    assert token
    stored = store.lease_token_hash("lease_1")
    assert stored == TokenHash(token).hex  # re-minted and recorded...
    assert stored != "prior-token-hash"  # ...INVALIDATING the spawn's original token
    assert token not in opened.command  # env only — never a printable surface


def test_takeover_env_is_bounded_to_identity_plus_path_and_home(tmp_path: Path) -> None:
    """What leaves the daemon is a bounded set: BLIZZARD_* identity
    plus PATH/HOME — never the daemon's TERM or an ``env_passthrough`` secret."""
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    opened = _service(store).open(_open_scope(store), force=False)

    # Forwarded: the execution vars an interactive resume needs from the daemon side.
    assert opened.env["PATH"] == "/daemon/venv/bin:/usr/bin"
    assert opened.env["HOME"] == "/daemon/home"
    # Withheld: the rest of the daemon's child env (FakeHarness plants both).
    assert "TERM" not in opened.env
    assert "FAKE_PASSTHROUGH_SECRET" not in opened.env
    assert set(opened.env) == {"PATH", "HOME"} | {k for k in opened.env if k.startswith("BLIZZARD_")}


def test_takeover_path_carries_the_workers_path_prepend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawn_executor: Executor
) -> None:
    """The takeover's forwarded ``PATH`` is built from the same configured
    :class:`AllowlistedEnv` the worker's own spawn/resume used, so an operator resuming a
    worker's session resolves the same ``[worker] path_prepend`` tools the worker did."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    process = FakeProbe()
    adapter = ClaudeCodeAdapter(
        worker_env=AllowlistedEnv.of((), path_prepend=("/opt/mise/shims",)),
        process=process,
        launcher=ProcessLauncher(process, executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    )

    opened = _service(store, harness=adapter).open(_open_scope(store), force=False)

    assert opened.env["PATH"] == "/opt/mise/shims:/usr/bin:/bin"


def test_takeover_env_withholds_a_capturing_bindings_telemetry_variables(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    """The re-minted token makes the real binding's identity env point every captured signal at the runner;
    none of it reaches an attended session."""
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)
    process = FakeProbe()
    captured = HarnessTelemetryOutcome.CAPTURED
    adapter = ClaudeCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        process=process,
        launcher=ProcessLauncher(process, executor=spawn_executor, children=CHILDREN),
        harness_telemetry=HarnessTelemetryPlan(traces=captured, metrics=captured, logs=captured),
        versions=version_probe(),
    )

    opened = _service(store, harness=adapter).open(_open_scope(store), force=False)

    assert opened.env["BLIZZARD_LEASE_TOKEN"]
    assert not [n for n in opened.env if n.startswith(("OTEL_", "CLAUDE_CODE_"))]


def _active_in(store: SqlAlchemyRunnerStore, chunk_id: str, lease_ids: set[str]) -> bool:
    active = store.active_lease_for_chunk(chunk_id)
    return active is not None and active.lease_id in lease_ids


# The entry: one decision transaction, an entry fact, and startup recovery of an interrupted entry
# --------------------------------------------------------------------------- #


def _interrupted_forced_entry(store: SqlAlchemyRunnerStore) -> None:
    """The durable state a crash right after a forced entry's decision transaction leaves: the takeover, its fence
    and the re-minted token — the worker not yet killed, no entry fact."""
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id="lease_1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=2,
        hold_epoch=1,
        opened_at=_NOW,
        fence_payload='{"chunk_id": "ch_1", "epoch": 2}',
        lease_token_hash="new-token-hash",
    )


def _recovery(store: SqlAlchemyRunnerStore, probe: FakeProbe) -> TakeoverRecovery:
    return TakeoverRecovery(
        takeover=store, leases=store, elicitations=store, process=probe, clock=FixedClock(_NOW + timedelta(minutes=1))
    )


def test_the_decision_transaction_is_all_or_none(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_lease_token("lease_1", "prior-token-hash", _NOW)

    with pytest.raises(SQLAlchemyError):
        record_takeover_in_unit(
            store,
            takeover_id="tko_1",
            chunk_id="ch_1",
            lease_id="lease_1",
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
            workdir="/ws/e1",
            fence_epoch=2,
            opened_at=_NOW,
            fence_payload="{}",
            lease_token_hash="new-token-hash",
            entered_at="not an instant",  # an unstorable instant makes the last write fail
        )

    assert store.open_takeover_for_chunk("ch_1") is None
    assert [f.kind for f in store.pending_outbound()] == [LEASE_MINTED]
    assert store.lease_token_hash("lease_1") == "prior-token-hash"


def test_a_successful_open_writes_its_entry_fact(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    probe = FakeProbe(alive={(100, "start-100")})

    _service(store, probe=probe).open(_open_scope(store), force=True)

    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.entered
    assert not record.interrupted()
    assert probe.killed == [100]


def test_an_entry_over_nothing_to_kill_writes_its_entry_in_the_decision(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    _service(store).open(_open_scope(store), force=False)

    record = store.open_takeover_for_chunk("ch_1")
    assert record is not None
    assert record.entered


def test_startup_recovery_kills_the_worker_and_ends_every_unentered_takeover(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    _interrupted_forced_entry(store)
    probe = FakeProbe(alive={(100, "start-100")})
    interrupted = store.open_takeover_for_chunk("ch_1")
    assert interrupted is not None
    assert interrupted.interrupted()

    ended = _recovery(store, probe).run()

    assert ended == 1
    assert probe.killed == [100]
    assert store.open_takeover_for_chunk("ch_1") is None
    # The fence stands and the lease stays open: the state of "entered, then left".
    assert store.latest_epoch("ch_1") == 2
    assert store.active_lease("lease_1") is not None
    # The operator's retry is admitted as a fresh entry.
    reopened = _service(store, probe=probe).open(_open_scope(store), force=True)
    assert reopened.takeover_id != "tko_1"
    # A repeat finds nothing to do.
    assert _recovery(store, probe).run() == 0


def _recovery_lease_reads(tmp_path: Path, size: int) -> list[str]:
    store = make_store(f"sqlite:///{tmp_path / f'runner-{size}.db'}")
    for index in range(size):
        chunk, lease, pid = f"ch_{index}", f"lease_{index}", 100 + index
        _seed_lease(store, chunk=chunk, lease=lease, pid=pid)
        record_takeover_in_unit(
            store,
            takeover_id=f"tko_{index}",
            chunk_id=chunk,
            lease_id=lease,
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
            workdir="/ws/e1",
            fence_epoch=2,
            hold_epoch=1,
            opened_at=_NOW,
            fence_payload=f'{{"chunk_id": "{chunk}", "epoch": 2}}',
            lease_token_hash=f"new-token-hash-{index}",
        )
    recovery = _recovery(store, FakeProbe())
    with support.capture_statements(store.engine) as statements:
        assert recovery.run() == size
    return [text for text, _ in statements if text.lstrip().startswith("SELECT") and "FROM leases" in text]


def test_startup_recovery_reads_are_flat_across_interrupted_takeovers(tmp_path: Path) -> None:
    """The interrupted takeovers' leases are read in one plural, whatever the set's size; the displacement's own
    per-lease elicitation probe and the per-takeover writes are not this read."""
    one, four = _recovery_lease_reads(tmp_path, 1), _recovery_lease_reads(tmp_path, 4)
    assert len(one) == len(four) == 1


def test_startup_recovery_leaves_an_entered_takeover_untouched(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_lease(store, pid=100)
    probe = FakeProbe(alive={(100, "start-100")})
    _service(store, probe=probe).open(_open_scope(store), force=True)
    probe.killed.clear()

    ended = _recovery(store, probe).run()

    assert ended == 0
    assert probe.killed == []
    assert store.open_takeover_for_chunk("ch_1") is not None
