"""A turn's task (component tier), driven through real ticks and real ``ActionLoop`` passes: a pass that never returns
to an ``await`` is cut off and routes nothing, three in a row go to a person, a build that raises or hangs ends its
turn, an end that fails to write is swept, a lever mid-turn waits for the turn's end, and ground moved under a
submission supersedes it. A visit keeps its first turn's terms and start, and a pass that waits records ``pending``.
Hubs take a generous wall-clock pass bound; only a case whose subject is the pass deadline opts into the short one."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from tests.support.hub_node_artifacts import record_hub_asset
from tests.support.scaffolding import (
    OP,
    TEST_HUB_ACTIONS,
    HubHarness,
    RepositorySeed,
    build_hub,
    default_project,
    hub_scoped,
    pointer_token,
    report_lease,
    stamp,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.hub.delivery.action_registry import HubActions
from winter_fleet.hub.delivery.flow_turn import BUILD_BOUND_SECONDS, TurnRunner
from winter_fleet.hub.domain.actions.check_observations import missing_checks
from winter_fleet.hub.domain.actions.effects import ActionEscalation, IEffectSink, Marker, MissingCapability, Pass
from winter_fleet.hub.domain.actions.visit import Visit
from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credentials import (
    CredentialDraft,
    CredentialUnavailable,
    IReadCredentialRepository,
)
from winter_fleet.hub.domain.config.forges import DEFAULT_RATE_RESERVE
from winter_fleet.hub.domain.config.repositories import (
    IReadRepositoryRecordRepository,
    RepositoryEdit,
    RepositoryId,
    ResolvedRepository,
)
from winter_fleet.hub.domain.config.secrets import SecretName
from winter_fleet.hub.domain.delivery.flows import Submission
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlows
from winter_fleet.hub.domain.delivery.reconcile import FlowLineReconciler
from winter_fleet.hub.domain.graph.actions import ActionSpec
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.kernel.forge_refusals import AuthRefusal, ClassifiedRefusal, ForgeDiagnostic
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectId
from winter_fleet.hub.domain.projects.targets import BranchTarget, ChunkTargetCapture
from winter_fleet.hub.forge.budget import BudgetKey, ForgeBudgets, ForgePriority
from winter_fleet.hub.forge.landing import (
    BranchRules,
    CommitEvidence,
    CommitPresence,
    Comparison,
    ForgeAuthRefused,
    ForgeUnavailable,
    TreeEntry,
    VisitForges,
)
from winter_fleet.hub.forge.rates import rate_dialect
from winter_fleet.hub.forge.registry import BudgetGate, ForgeCallRefused, ForgeRegistry, RefsHandle, TurnCutOff
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.flow_store import FlowStore
from winter_fleet.tools.invariants import hub_invariants

#: The pass bound a hub here takes by default: long enough that no ordinary pass, however loaded the machine, meets it.
_BOUND = 60.0
#: The bound a deadline-subject case opts into; with the grace, its pass is let go 0.6s after it is handed over.
_SHORT_BOUND = 0.3
_GRACE = timedelta(seconds=0.3)
_REPO = "acme/widget"


class _Hooked:
    """A landing action calling ``hook`` mid-pass, then answering ``answer``."""

    spec = ActionSpec(
        name="test.hooked",
        args=frozenset(),
        required_args=frozenset(),
        answers=frozenset({"pending", "awaiting-merge", "landed", "failure"}),
        answers_from_arg=None,
        lands=True,
    )

    def __init__(self) -> None:
        self.answer = Pass(choice="pending")
        self.hook: Callable[[Visit], None] = lambda visit: None
        self.passes = 0
        self.forges: list[VisitForges] = []

    async def take(self, visit: Visit, forges: VisitForges, effects: IEffectSink) -> Pass:
        self.passes += 1
        self.forges.append(forges)
        self.hook(visit)
        return self.answer


class _BlockThenMark:
    """Holds the loop's thread past any deadline, then hands over a marker."""

    spec = ActionSpec(
        name="test.block-then-mark",
        args=frozenset(),
        required_args=frozenset(),
        answers=frozenset({"success"}),
        answers_from_arg=None,
        lands=False,
    )

    async def take(self, visit: Visit, forges: VisitForges, effects: IEffectSink) -> Pass:
        import time

        time.sleep(1.0)
        await effects.record(Marker("late", "written after the deadline"))
        return Pass(choice="success")


class _Mark:
    """Hands over one marker, then answers ``success``."""

    spec = ActionSpec(
        name="test.mark",
        args=frozenset(),
        required_args=frozenset(),
        answers=frozenset({"success"}),
        answers_from_arg=None,
        lands=False,
    )

    async def take(self, visit: Visit, forges: VisitForges, effects: IEffectSink) -> Pass:
        await effects.record(Marker("in-flight", "x"))
        return Pass(choice="success")


def _graph(action: str, args: str = "") -> str:
    return f"""
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: step
        fail:
          description: Incomplete.
          to: build
  step:
    executor: hub
    {"poll_interval: 30" if action == "test.hooked" else ""}
    action: {action}{args}
    judgement:
      choices:
        success:
          description: Done.
          to: done
        landed:
          description: Landed.
          to: done
        failure:
          description: Failed.
          to: build
"""


class _World:
    def __init__(self, tmp_path: Path, *, pass_seconds: float = _BOUND, two_repos: bool = False) -> None:
        self.hooked = _Hooked()
        actions = HubActions.of([*TEST_HUB_ACTIONS.implementations.values(), self.hooked, _BlockThenMark(), _Mark()])
        repositories = None
        if two_repos:
            repositories = (
                RepositorySeed(
                    "http://forge.fixture", "acme", "gadget", "main", "fixture-forge-token", LandingPolicy.PARK
                ),
                RepositorySeed(
                    "http://forge.fixture", "acme", "widget", "main", "fixture-forge-token", LandingPolicy.FAST_FORWARD
                ),
            )
        self.hub: HubHarness = build_hub(
            tmp_path,
            actions=actions,
            action_pass_seconds=pass_seconds,
            action_pass_grace=_GRACE,
            repositories=repositories,
        )
        self.two_repos = two_repos
        self.minted = 0

    @property
    def turns(self) -> TurnRunner:
        return self.hub.default_adapter(TurnRunner)

    def at_step(self, action: str, args: str = "") -> str:
        """A chunk standing at ``step``, which names ``action``."""
        self.minted += 1
        ref = str(self.minted)
        hub = self.hub
        resp = hub.client.post("/api/graphs", json={"definition_yaml": _graph(action, args)})
        assert resp.status_code == 201, resp.text
        resp = hub.client.post("/api/chunks", json={"tokens": [pointer_token({"source": "default", "ref": ref})]})
        chunk_id = resp.json()["chunk_id"]
        hub.promote(chunk_id)
        claim = hub.client.post(
            "/api/fleet/routes",
            json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": [f"env-{ref}"]},
        )
        assert claim.status_code == 201, claim.text
        report_lease(hub, chunk_id, epoch=1, seq=1)
        build = claim.json()["envelope"]["node"]["node_id"]
        done = hub.client.post(
            f"/api/fleet/chunks/{chunk_id}/completions",
            json={
                "choice": "pass",
                "epoch": 1,
                "runner_id": "r1",
                "from_node_id": build,
                "check_results": [],
                "artifacts": [
                    {"name": f"w{i}", "kind": "git_commit", "repo": repo, "branch_name": "b", "commit_hash": "a" * 40}
                    for i, repo in enumerate(("acme/gadget", _REPO) if self.two_repos else (_REPO,))
                ],
            },
        )
        assert done.status_code == 200, done.text
        assert self.detail(chunk_id)["current_node_name"] == "step"
        return chunk_id

    def tick(self) -> None:
        self.hub.take_turns()
        self.hub.clock.advance(timedelta(seconds=1))

    def detail(self, chunk_id: str) -> dict[str, Any]:
        return self.hub.client.get(f"/api/chunks/{chunk_id}").json()

    def outcomes(self, chunk_id: str) -> list[str | None]:
        joined = s.hub_turns.join(s.flow_submissions, s.hub_turns.c.submission_id == s.flow_submissions.c.submission_id)
        with self.hub.engine.connect() as conn:
            return list(
                conn.execute(
                    hub_scoped(
                        select(s.hub_turns.c.outcome)
                        .select_from(joined)
                        .where(s.flow_submissions.c.chunk_id == chunk_id)
                        .order_by(s.hub_turns.c.started_at, s.hub_turns.c.turn_id)
                    )
                ).scalars()
            )

    def submission(self, chunk_id: str, *, epoch: int = 1) -> Submission:
        graph = self.hub.default_adapter(IReadGraphRepository).get(self.detail(chunk_id)["graph_id"])
        assert graph is not None
        step = graph.node_by_name("step")
        assert step is not None
        sub = self.hub.default_adapter(IReadFlows).submission_for_visit(chunk_id, node_id=step.node_id, epoch=epoch)
        assert sub is not None
        return sub

    def events(self, kind: str) -> list[Any]:
        with self.hub.engine.connect() as conn:
            return list(conn.execute(hub_scoped(select(s.event_log).where(s.event_log.c.kind == kind))).all())


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


# --- a turn that cannot end -------------------------------------------------------------------------------------


def test_a_pass_blocked_past_its_deadline_is_cut_off_routing_nothing(tmp_path: Path) -> None:
    world = _World(tmp_path, pass_seconds=_SHORT_BOUND)
    chunk_id = world.at_step("test.block", ' \n    with: {seconds: ["1.5"]}')

    world.tick()

    assert world.outcomes(chunk_id) == ["cut-off"]
    assert world.detail(chunk_id)["current_node_name"] == "step"
    assert world.submission(chunk_id).closed is None
    (overran,) = world.events("hub-action-overran")
    assert json.loads(overran.detail)["bound_seconds"] == pytest.approx(0.6)


def test_three_cut_offs_in_a_row_escalate_the_fourth_turn_one_epoch_up(tmp_path: Path) -> None:
    world = _World(tmp_path, pass_seconds=_SHORT_BOUND)
    chunk_id = world.at_step("test.block", ' \n    with: {seconds: ["0.8"]}')

    for _ in range(4):
        world.tick()

    assert world.outcomes(chunk_id) == ["cut-off", "cut-off", "cut-off", "escalated"]
    detail = world.detail(chunk_id)
    assert detail["status"] == "needs_human"
    with world.hub.engine.connect() as conn:
        cause, epoch, stuck = conn.execute(
            hub_scoped(select(s.escalations.c.cause, s.escalations.c.epoch, s.escalations.c.detail))
        ).one()
    assert (cause, epoch) == ("hub-action-stuck", 2)
    assert "hub action `test.block` at node `step`" in stuck
    assert f"at its 0.6s pass deadline or its {BUILD_BOUND_SECONDS:g}s build bound" in stuck


def test_a_node_s_own_timeout_and_threshold_bound_its_turns_and_name_its_escalation(tmp_path: Path) -> None:
    world = _World(tmp_path)
    keys = "\n    stuck_after: 1\n    action_timeout_seconds: 1"
    chunk_id = world.at_step("test.block", f' \n    with: {{seconds: ["2"]}}{keys}')

    for _ in range(2):
        world.tick()

    assert world.outcomes(chunk_id) == ["cut-off", "escalated"]
    (overran,) = world.events("hub-action-overran")
    assert json.loads(overran.detail)["bound_seconds"] == pytest.approx(1.3)
    with world.hub.engine.connect() as conn:
        stuck = conn.execute(hub_scoped(select(s.escalations.c.detail))).scalar_one()
    assert "was cut off on each of its last 1 turns" in stuck
    assert "at its 1.3s pass deadline" in stuck


def test_an_interrupted_turn_neither_counts_toward_the_run_nor_resets_it(tmp_path: Path) -> None:
    world = _World(tmp_path, pass_seconds=_SHORT_BOUND)
    chunk_id = world.at_step("test.block", ' \n    with: {seconds: ["0.8"]}')
    world.tick()
    world.tick()
    with world.hub.engine.begin() as conn:  # a hub restart between the second cut-off and the next turn
        conn.execute(
            insert(s.hub_turns).values(
                stamp(
                    s.hub_turns,
                    turn_id="htn_restart",
                    submission_id=world.submission(chunk_id).submission_id,
                    started_at=world.hub.clock.now(),
                    ended_at=world.hub.clock.now(),
                    outcome="interrupted",
                )
            )
        )
    world.hub.clock.advance(timedelta(seconds=1))

    world.tick()
    world.tick()

    assert world.outcomes(chunk_id) == ["cut-off", "cut-off", "interrupted", "cut-off", "escalated"]


def test_an_effect_handed_over_after_the_deadline_raises_into_the_pass_and_writes_nothing(tmp_path: Path) -> None:
    world = _World(tmp_path, pass_seconds=_SHORT_BOUND)
    chunk_id = world.at_step("test.block-then-mark")

    world.tick()
    asyncio.run(asyncio.sleep(1.0))  # the loop's thread comes back and hands its marker to a closed sink

    assert world.outcomes(chunk_id) == ["cut-off"]
    assert "late" not in {
        a.name for a in world.hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)
    }


def test_an_effect_write_in_flight_at_the_deadline_commits_before_the_turns_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, pass_seconds=_SHORT_BOUND)
    chunk_id = world.at_step("test.mark")
    write = TurnRunner.write_effect
    seen: list[bool] = []

    def slow(self: TurnRunner, *args: Any) -> Any:
        import time

        time.sleep(1.0)  # past the 0.6s deadline
        return write(self, *args)

    end = FlowStore.end_turn

    def observed(self: FlowStore, turn_id: str, **kwargs: Any) -> tuple[FlowFactWritten, ...] | None:
        seen.append(
            world.hub.default_adapter(IReadChunkArtifactsRepository).has_hub_artifact(
                chunk_id, node_id=world.submission(chunk_id).node_id, epoch=1, name="in-flight"
            )
        )
        return end(self, turn_id, **kwargs)

    monkeypatch.setattr(TurnRunner, "write_effect", slow)
    monkeypatch.setattr(FlowStore, "end_turn", observed)

    world.tick()

    assert world.outcomes(chunk_id) == ["cut-off"]
    assert seen == [True]


def test_a_forge_call_after_the_cut_off_is_refused_before_it_is_sent() -> None:
    calls: list[str] = []

    class _Adapter:
        async def branch_tip(self, branch: str) -> str | None:
            calls.append(branch)
            return None

        async def branch_rules(self, branch: str) -> BranchRules:
            raise AssertionError("not called")

        async def compare(self, base: str, head: str, *, complete: bool = False) -> Comparison:
            raise AssertionError("not called")

        async def commit_exists(self, revision: str) -> CommitPresence:
            raise AssertionError("not called")

        async def commit_evidence(self, revision: str) -> CommitEvidence:
            raise NotImplementedError

        async def tree_evidence(self, revision: str) -> tuple[TreeEntry, ...]:
            raise NotImplementedError

        async def blob_evidence(self, revision: str) -> bytes:
            raise NotImplementedError

        async def advance_ref(self, branch: str, expected: str, revision: str) -> None:
            raise AssertionError("not called")

        async def merge_into(self, branch: str, revision: str, message: str) -> str | None:
            raise AssertionError("not called")

        async def create_ref(self, branch: str, revision: str) -> None:
            raise AssertionError("not called")

        async def delete_ref(self, branch: str) -> None:
            raise AssertionError("not called")

    flag = TurnCutOff()
    gate = BudgetGate(
        ForgeBudgets(
            clock=FixedClock(datetime(2026, 10, 29, tzinfo=UTC)),
            dialects=rate_dialect,
            reserve_for=lambda _: DEFAULT_RATE_RESERVE,
        ),
        BudgetKey("frg_fixture", None),
        ForgePriority.LANDING,
    )
    refs = RefsHandle(_Adapter(), frozenset({Capability.REFS_READ}), gate, flag)
    flag.set()

    with pytest.raises(ForgeCallRefused):
        asyncio.run(refs.branch_tip("main"))
    assert calls == []


def test_a_build_that_raises_routes_failure_with_its_traceback(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    chunk_id = world.at_step("test.answer", " \n    with: {choice: [success]}")

    def broken(self: TurnRunner, *args: Any) -> Any:
        raise RuntimeError("a malformed artifact")

    monkeypatch.setattr(TurnRunner, "resolve", broken)

    world.tick()

    assert world.outcomes(chunk_id) == ["failure"]
    assert world.detail(chunk_id)["current_node_name"] == "build"
    (log,) = [
        a
        for a in world.hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)
        if a.name == "hub-log.test.answer"
    ]
    assert "a malformed artifact" in log.data


def test_a_build_held_past_its_bound_ends_its_turn_cut_off_and_routes_nothing(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = world.at_step("test.answer", " \n    with: {choice: [success]}")
    monkeypatch.setattr(world.turns, "_build_bound", 0.2)
    resolve = TurnRunner.resolve

    def slow(self: TurnRunner, *args: Any) -> Any:
        import time

        time.sleep(0.6)
        return resolve(self, *args)

    monkeypatch.setattr(TurnRunner, "resolve", slow)

    world.tick()
    asyncio.run(asyncio.sleep(0.6))  # the build finishes, and finds its turn let go

    assert world.outcomes(chunk_id) == ["cut-off"]
    assert world.detail(chunk_id)["current_node_name"] == "step"
    assert [json.loads(e.detail)["bound"] for e in world.events("turn-interrupted")] == [0.2]


def test_a_turn_whose_end_fails_to_write_is_swept_and_its_chunk_lands_on_its_next_turn(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = world.at_step("test.answer", " \n    with: {choice: [success]}")
    end = FlowStore.end_turn
    failures = [RuntimeError("connection dropped")]

    def failing(self: FlowStore, *args: Any, **kwargs: Any) -> tuple[FlowFactWritten, ...] | None:
        if failures:
            raise failures.pop()
        return end(self, *args, **kwargs)

    monkeypatch.setattr(FlowStore, "end_turn", failing)

    world.tick()
    assert world.detail(chunk_id)["current_node_name"] == "step"  # the transition rolled back with the end
    world.tick()
    world.tick()

    assert world.outcomes(chunk_id) == ["interrupted", "success"]
    assert world.events("turn-interrupted")
    assert world.detail(chunk_id)["status"] == "done"


# --- levers ---------------------------------------------------------------------------------------------------------


def test_a_chunk_stopped_mid_turn_keeps_its_branch_busy_and_closes_stopped_at_the_turns_end(world: _World) -> None:
    chunks = {world.at_step("test.hooked"), world.at_step("test.hooked")}
    seen: dict[str, Any] = {}

    def stop_mid_pass(visit: Visit) -> None:
        if seen:
            return
        stopped = visit.chunk.chunk_id
        assert world.hub.client.post(f"/api/chunks/{stopped}/stop", json={}).status_code in (200, 202)
        lines = world.hub.default_adapter(FlowLineReconciler)
        lines.reconcile(0)
        seen.update(chunk=stopped, admitted=lines.admit(0, world.hub.clock.now()))
        seen["closed"] = world.submission(stopped).closed

    world.hooked.hook = stop_mid_pass
    world.hooked.answer = Pass(choice="landed")

    world.tick()

    chunk_id = seen.pop("chunk")
    (waiting,) = chunks - {chunk_id}
    assert seen == {"admitted": [], "closed": None}
    assert world.outcomes(chunk_id) == ["landed"]
    assert world.submission(chunk_id).closed == "stopped"
    assert world.detail(chunk_id)["status"] == "stopped"
    world.tick()
    assert world.outcomes(waiting) == ["landed"]


def test_a_chunk_stopped_mid_turn_whose_end_fails_closes_stopped_by_the_sweep(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = world.at_step("test.hooked")

    def stop(visit: Visit) -> None:
        world.hub.client.post(f"/api/chunks/{chunk_id}/stop", json={})

    world.hooked.hook = stop
    world.hooked.answer = Pass(choice="landed")
    end = FlowStore.end_turn
    failures = [RuntimeError("lock timeout")]

    def failing(self: FlowStore, *args: Any, **kwargs: Any) -> tuple[FlowFactWritten, ...] | None:
        if failures:
            raise failures.pop()
        return end(self, *args, **kwargs)

    monkeypatch.setattr(FlowStore, "end_turn", failing)

    world.tick()
    world.tick()
    world.tick()

    assert world.outcomes(chunk_id) == ["interrupted"]
    assert world.submission(chunk_id).closed == "stopped"


# --- ground moved under a submission ------------------------------------------------------------------------------


def _forget_targets(world: _World, chunk_id: str) -> None:
    """Drop the chunk's captured targets, as for a chunk claimed and submitted before targets were captured."""
    with world.hub.engine.begin() as conn:
        conn.execute(
            hub_scoped(s.chunk_repository_targets.delete().where(s.chunk_repository_targets.c.chunk_id == chunk_id))
        )


def _captured(world: _World, chunk_id: str) -> list[tuple[str, bool]]:
    with world.hub.engine.connect() as conn:
        rows = conn.execute(
            hub_scoped(
                select(s.chunk_repository_targets.c.base_branch, s.chunk_repository_targets.c.inherited).where(
                    s.chunk_repository_targets.c.chunk_id == chunk_id
                )
            )
        ).all()
    return [(row.base_branch, row.inherited) for row in rows]


def test_a_base_branch_edited_while_waiting_moves_neither_the_submission_nor_its_branch(world: _World) -> None:
    chunk_id = world.at_step("test.hooked")
    world.tick()  # pending: it waits in the line of `main`
    record = world.hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)[0]
    world.hub.default_adapter(ConfigAuthoring).edit_repository(record, RepositoryEdit(base_branch="trunk"), OP)
    world.hub.clock.advance(timedelta(seconds=31))

    world.tick()

    assert world.outcomes(chunk_id) == ["pending", "pending"]
    submission = world.submission(chunk_id)
    assert submission.generation == 0
    assert [f.branch for f in submission.flows] == ["main"]
    assert _captured(world, chunk_id) == [("main", True)]


def test_a_chunk_with_no_captured_target_captures_the_live_branch_when_it_resubmits(world: _World) -> None:
    chunk_id = world.at_step("test.hooked")
    world.tick()  # pending: it waits in the line of `main`
    _forget_targets(world, chunk_id)
    record = world.hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)[0]
    world.hub.default_adapter(ConfigAuthoring).edit_repository(record, RepositoryEdit(base_branch="trunk"), OP)
    world.hub.clock.advance(timedelta(seconds=31))
    passes = world.hooked.passes

    world.tick()
    world.hub.flow_driver.wake()
    world.tick()

    assert world.hooked.passes == passes + 1  # no pass on the old submission; one on the new
    old = world.hub.default_adapter(IReadFlows).submission_for_visit(
        chunk_id, node_id=world.submission(chunk_id).node_id, epoch=1
    )
    assert old is not None and old.generation == 1
    assert [f.branch for f in old.flows] == ["trunk"]
    assert world.outcomes(chunk_id) == ["pending", "superseded", "pending"]
    assert _captured(world, chunk_id) == [("trunk", True)]


def test_a_resubmitted_visit_keeps_the_moment_its_first_turn_started(world: _World) -> None:
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = world.at_step("test.hooked")
    first_started = world.hub.clock.now()
    world.tick()
    _forget_targets(world, chunk_id)
    record = world.hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)[0]
    world.hub.default_adapter(ConfigAuthoring).edit_repository(record, RepositoryEdit(base_branch="trunk"), OP)
    world.hub.clock.advance(timedelta(seconds=31))

    world.tick()
    world.hub.flow_driver.wake()
    world.tick()

    assert world.submission(chunk_id).generation == 1
    assert [visit.first_turn_at for visit in visits] == [first_started, first_started]
    assert visits[-1].now > first_started


# --- the terms a visit lands by -----------------------------------------------------------------------------------


def test_visit_uses_captured_history_after_repository_edit(world: _World) -> None:
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = world.at_step("test.hooked")
    with world.hub.engine.begin() as conn:
        conn.execute(
            hub_scoped(
                update(s.chunk_repository_targets)
                .where(s.chunk_repository_targets.c.chunk_id == chunk_id)
                .values(history="linear")
            )
        )
        conn.execute(hub_scoped(update(s.repositories).values(history="single-commit")))
    world.tick()
    assert visits[-1].resolution.targets[0].history == RepositoryHistory.LINEAR


def test_a_visit_built_after_an_edit_lands_by_the_terms_its_first_turn_took(world: _World) -> None:
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = world.at_step("test.hooked")
    world.tick()
    record = world.hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)[0]
    project = world.hub.default_adapter(IReadProjectRepository).get(ProjectId(default_project(world.hub.engine)))
    assert project is not None
    world.hub.default_adapter(ProjectAuthoring).order_repositories(project, [record], OP)
    world.hub.clock.advance(timedelta(seconds=31))

    world.tick()

    assert len(visits) == 2
    terms = world.hub.default_adapter(IReadFlows).terms_of(world.submission(chunk_id).submission_id)
    assert set(terms) == {record.repository_id}
    taken = terms[record.repository_id]
    assert (taken.landing_policy, taken.landing_position) == ("merge-on-checks", None)
    assert visits[-1].project.positions[record.repository_id] == 1.0
    assert [target.landing_policy for target in visits[-1].resolution.targets] == [taken.landing_policy]
    assert [target.landing_position for target in visits[-1].resolution.targets] == [None]
    assert visits[-1].now == world.hub.clock.now() - timedelta(seconds=1)  # the tick steps the clock after its pass
    assert all(row.produced_at is not None for row in visits[-1].artifacts)
    standing = [v for v in hub_invariants(world.hub.engine).run() if v.invariant == "hub:submission-terms-standing"]
    assert standing == []


def test_a_pass_that_waits_records_a_pending_wait(world: _World) -> None:
    chunk_id = world.at_step("test.hooked")

    world.tick()

    facts = world.hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert facts is not None
    assert [(poll.kind, poll.last_polled_at) for poll in facts.hub_node_polls] == [("pending", None)]


def test_any_landing_action_scopes_a_parked_watch_to_its_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, two_repos=True)
    chunk_id = world.at_step("test.hooked")
    graph = world.hub.default_adapter(IReadGraphRepository).get(world.detail(chunk_id)["graph_id"])
    assert graph is not None
    step = graph.node_by_name("step")
    assert step is not None
    record_hub_asset(
        world.hub,
        chunk_id,
        node_id=step.node_id,
        node_name="step",
        epoch=1,
        name="delivery-pr/acme/gadget/4",
        content="4",
    )
    records = {
        record.fields.repo: record.repository_id
        for record in world.hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)
    }
    watched, sibling = records["gadget"], records["widget"]
    offered_calls: list[object] = []
    forge_calls: list[object] = []
    forges = world.hub.default_adapter(ForgeRegistry)
    offered = forges.offered
    repository_forge = forges.repository_forge

    def check_offered(forge: Any, repository: Any) -> frozenset[Capability]:
        offered_calls.append(repository)
        if repository == sibling:
            return frozenset()
        return offered(forge, repository)

    def open_forge(repository: Any, **kwargs: Any) -> Any:
        forge_calls.append(repository)
        assert repository != sibling
        return repository_forge(repository, **kwargs)

    def required(target: ResolvedRepository) -> frozenset[Capability]:
        return frozenset({Capability.CHANGES_READ})

    monkeypatch.setattr(world.turns, "_requirements", {"test.hooked": required})
    monkeypatch.setattr(forges, "offered", check_offered)
    monkeypatch.setattr(forges, "repository_forge", open_forge)

    world.tick()

    assert world.outcomes(chunk_id) == ["pending"]
    assert offered_calls and set(offered_calls) == {watched}
    assert forge_calls == [watched]
    assert set(world.hooked.forges[0]) == {watched}


def test_a_nonlanding_action_does_not_consult_the_parked_watch(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    chunk_id = world.at_step("test.answer", " \n    with: {choice: [success]}")

    def unexpected(visit: Visit) -> None:
        raise AssertionError("nonlanding action asked for a parked watch")

    monkeypatch.setattr(Visit, "watched_repo", unexpected)
    world.tick()

    assert world.outcomes(chunk_id) == ["success"]


# --- a credential that builds no authorization ------------------------------------------------------------------


def _act_with(world: _World, credential_id: str) -> None:
    """Point every repository at ``credential_id``; no verb writes ``credential_id`` yet."""
    with world.hub.engine.begin() as conn:
        conn.execute(hub_scoped(update(s.repositories).values(credential_id=credential_id)))


def _retired_credential(world: _World) -> str:
    authoring = world.hub.default_adapter(ConfigAuthoring)
    authoring.create_secret(SecretName.parse("deploy"), "tok-deploy", OP)
    (repository,) = world.hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)
    draft = CredentialDraft(
        slug="deploy",
        name=None,
        forge_id=repository.fields.forge_id,
        binding="github.token",
        secret_name="deploy",
        settings={},
    )
    credential = authoring.create_credential(draft, OP)
    authoring.retire_credential(credential, OP)
    return credential.credential_id


def _refusal(world: _World, chunk_id: str) -> str | None:
    artifacts = world.hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)
    return next((a.data for a in artifacts if a.name == "hub-log.repository-secret-unavailable"), None)


def test_a_repository_whose_credential_is_unknown_refuses_the_turn_before_any_pass(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repository,) = world.hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)
    chunk_id = world.at_step("test.hooked")
    credentials = world.hub.default_adapter(IReadCredentialRepository)

    def unknown(credential_id: CredentialId) -> None:
        return None

    monkeypatch.setattr(credentials, "get", unknown)

    world.tick()

    assert world.hooked.passes == 0
    refusal = _refusal(world, chunk_id)
    assert refusal is not None and f"credential {repository.fields.credential_id} is unknown" in refusal
    assert world.detail(chunk_id)["current_node_name"] == "build"


def test_a_repository_whose_credential_is_retired_refuses_the_turn_before_any_pass(world: _World) -> None:
    _act_with(world, _retired_credential(world))
    chunk_id = world.at_step("test.hooked")

    world.tick()

    assert world.hooked.passes == 0
    refusal = _refusal(world, chunk_id)
    assert refusal is not None and "credential deploy is retired" in refusal
    assert world.detail(chunk_id)["current_node_name"] == "build"


def test_a_credential_unavailable_while_checking_what_the_forge_offers_refuses_the_turn(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = world.at_step("test.hooked")

    def unavailable(forge: Any, repository: Any) -> frozenset[Capability]:
        raise CredentialUnavailable("secret fixture-forge-token", retired=True)

    def required(target: ResolvedRepository) -> frozenset[Capability]:
        return frozenset({Capability.CHANGES_READ})

    monkeypatch.setattr(world.turns, "_requirements", {"test.hooked": required})
    monkeypatch.setattr(world.hub.default_adapter(ForgeRegistry), "offered", unavailable)

    world.tick()

    assert world.hooked.passes == 0
    refusal = _refusal(world, chunk_id)
    assert refusal is not None and "secret fixture-forge-token is retired" in refusal


def test_a_credential_retired_before_a_missing_capability_escalates_still_escalates_naming_none(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def escalating(visit: Visit) -> None:
        target = visit.resolution.targets[0]
        missing = MissingCapability.of(RepositoryId(target.record), [Capability.CHANGES_READ])
        world.hooked.answer = Pass(
            choice=None, escalation=ActionEscalation(EscalationCause.FORGE_CAPABILITY_MISSING, "needs a read", missing)
        )

    def retired(repository: Any) -> Any:
        raise CredentialUnavailable("secret fixture-forge-token", retired=True)

    world.hooked.hook = escalating
    chunk_id = world.at_step("test.hooked")
    # Only the escalation asks for the authorization again: the turn's own build has already read it.
    monkeypatch.setattr(world.hub.default_adapter(ForgeRegistry), "authorization", retired)

    world.tick()

    assert world.hooked.passes == 1
    assert world.outcomes(chunk_id) == ["escalated"]
    assert world.detail(chunk_id)["escalation"]["cause"] == "forge-capability-missing"
    with world.hub.engine.connect() as conn:
        rows = conn.execute(
            hub_scoped(
                select(s.event_log.c.detail).where(
                    s.event_log.c.chunk_id == chunk_id, s.event_log.c.kind == "forge-capability-missing"
                )
            )
        ).scalars()
        payloads = [json.loads(row) for row in rows]
    assert [payload["credential"] for payload in payloads] == [None]
    assert [payload["capability"] for payload in payloads] == [str(Capability.CHANGES_READ)]


# --- a forge that refuses the access an authorization is built on --------------------------------------------------


def _suspended() -> ForgeAuthRefused:
    """The refusal of an App installation's suspended mint, as the forge registry raises it at build."""
    diagnostic = ForgeDiagnostic(
        status=403,
        operation="mint_token",
        endpoint="POST /app/installations/{installation_id}/access_tokens",
        repository=_REPO,
        message="This installation has been suspended",
        documentation_url=None,
        request_id=None,
        accepted_permissions=None,
        credential="app",
        binding="github.app-installation",
    )
    return ForgeAuthRefused(ClassifiedRefusal(AuthRefusal.INSTALLATION_SUSPENDED, diagnostic))


def _forge_auth(world: _World, chunk_id: str) -> tuple[str, str]:
    with world.hub.engine.connect() as conn:
        cause, detail = conn.execute(
            hub_scoped(
                select(s.escalations.c.cause, s.escalations.c.detail).where(s.escalations.c.chunk_id == chunk_id)
            )
        ).one()
        kinds = conn.execute(hub_scoped(select(s.event_log.c.kind).where(s.event_log.c.chunk_id == chunk_id))).scalars()
        assert "forge-auth-refused" in list(kinds)
    return cause, detail


def test_a_forge_refusing_the_access_checked_for_what_it_offers_escalates_forge_auth_before_any_pass(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = world.at_step("test.hooked")

    def refused(forge: Any, repository: Any) -> frozenset[Capability]:
        raise _suspended()

    def required(target: ResolvedRepository) -> frozenset[Capability]:
        return frozenset({Capability.CHANGES_READ})

    monkeypatch.setattr(world.turns, "_requirements", {"test.hooked": required})
    monkeypatch.setattr(world.hub.default_adapter(ForgeRegistry), "offered", refused)

    world.tick()

    assert world.hooked.passes == 0
    cause, detail = _forge_auth(world, chunk_id)
    assert cause == "forge-auth"
    assert "the App's installation is suspended" in detail and "Unsuspend the App's installation." in detail
    assert "Credential app (github.app-installation)." in detail
    check, requeue, need = detail.splitlines()[-3:]
    tenant = check.split("--tenant ")[1].split()[0]
    assert check == f"winter hub credential check app --repo acme-widget --tenant {tenant} --hub-url <hub>"
    assert requeue == f"winter hub chunk requeue {chunk_id} --tenant {tenant} --hub-url <hub>"
    assert "public_url" in need


def test_a_forge_refusing_the_access_its_roles_are_built_on_escalates_forge_auth_before_any_pass(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = world.at_step("test.hooked")

    def refused(repository: Any, *, cut_off: Any, priority: Any) -> Any:
        raise _suspended()

    monkeypatch.setattr(world.hub.default_adapter(ForgeRegistry), "repository_forge", refused)

    world.tick()

    assert world.hooked.passes == 0
    cause, detail = _forge_auth(world, chunk_id)
    assert cause == "forge-auth" and f"{_REPO} on forge" in detail


def test_a_forge_that_does_not_answer_while_its_roles_are_built_waits_pending_before_any_pass(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = world.at_step("test.hooked")

    def silent(repository: Any, *, cut_off: Any, priority: Any) -> Any:
        raise ForgeUnavailable("the installation could not be read: ReadTimeout")

    monkeypatch.setattr(world.hub.default_adapter(ForgeRegistry), "repository_forge", silent)

    world.tick()

    assert world.hooked.passes == 0
    assert "failure" not in world.outcomes(chunk_id)
    facts = world.hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert facts is not None
    assert [poll.kind for poll in facts.hub_node_polls] == ["pending"]


# --- the visit's log --------------------------------------------------------------------------------------------


def _hub_logs(world: _World, chunk_id: str) -> list[str]:
    artifacts = world.detail(chunk_id)["artifacts"]
    return [a["content"] for a in artifacts if a["name"] == "hub-log.test.hooked"]


def test_only_the_pass_that_ends_the_visit_writes_its_hub_log(world: _World) -> None:
    world.hooked.answer = Pass(choice="pending", log=("re-polling",))
    chunk_id = world.at_step("test.hooked")
    world.tick()
    assert _hub_logs(world, chunk_id) == []

    world.hooked.answer = Pass(choice="landed", log=(f"{_REPO} landed at m1",))
    world.hub.clock.advance(timedelta(seconds=31))
    world.tick()

    assert _hub_logs(world, chunk_id) == [f"{_REPO} landed at m1\n"]


# --- the final pass at the poll deadline ------------------------------------------------------------------------


def _past_deadline(world: _World) -> str:
    """A chunk whose first pass waited, with the clock now past the node's poll deadline."""
    chunk_id = world.at_step("test.hooked")
    world.tick()
    world.hub.clock.advance(timedelta(hours=4))
    return chunk_id


def _polls(world: _World, chunk_id: str) -> list[str]:
    facts = world.hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert facts is not None
    return [poll.kind for poll in facts.hub_node_polls]


def _bounce_causes(world: _World, chunk_id: str) -> list[str]:
    return [bounce["cause"] for bounce in world.detail(chunk_id)["bounces"]]


def test_a_final_pass_that_waits_times_out_without_recording_a_wait(world: _World) -> None:
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = _past_deadline(world)

    world.tick()

    assert [visit.final_pass for visit in visits] == [False, True]
    assert _bounce_causes(world, chunk_id) == ["poll-timeout"]
    assert _polls(world, chunk_id) == ["pending"]
    assert _hub_logs(world, chunk_id) == ["the poll timeout ended the visit\n"]


def test_a_final_pass_that_answers_a_choice_routes_it(world: _World) -> None:
    chunk_id = _past_deadline(world)
    world.hooked.answer = Pass(choice="landed")

    world.tick()

    assert world.outcomes(chunk_id)[-1] == "landed"
    assert "poll-timeout" not in _bounce_causes(world, chunk_id)


def test_a_final_pass_awaiting_a_person_records_that_wait_and_does_not_bounce(world: _World) -> None:
    chunk_id = _past_deadline(world)
    world.hooked.answer = Pass(choice="awaiting-merge", log=("waiting on a person",))

    world.tick()

    assert _polls(world, chunk_id) == ["pending", "awaiting-merge"]
    assert _bounce_causes(world, chunk_id) == []
    assert _hub_logs(world, chunk_id) == []


def test_a_final_pass_that_waits_with_an_empty_check_observation_escalates_missing_checks(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_id = _past_deadline(world)
    passes_when_read: list[int] = []

    def observed(markers: object, node_id: str, epoch: int) -> ActionEscalation:
        passes_when_read.append(world.hooked.passes)
        return missing_checks(_REPO, "merge-on-checks", "sha1", world.hub.clock.now())

    monkeypatch.setattr("winter_fleet.hub.delivery.flow_turn.timeout_observation", observed)

    world.tick()

    assert passes_when_read == [2]  # read after the final pass, which may have recorded an observation
    assert world.detail(chunk_id)["escalation"]["cause"] == "missing-checks"
    assert _bounce_causes(world, chunk_id) == []


def test_a_silent_forge_at_a_final_build_times_out(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    chunk_id = _past_deadline(world)

    def silent(repository: Any, *, cut_off: Any, priority: Any) -> Any:
        raise ForgeUnavailable("the installation could not be read: ReadTimeout")

    monkeypatch.setattr(world.hub.default_adapter(ForgeRegistry), "repository_forge", silent)

    world.tick()

    assert world.hooked.passes == 1
    assert _bounce_causes(world, chunk_id) == ["poll-timeout"]


def test_first_delivery_captures_retired_history_across_polls_and_edits(tmp_path: Path) -> None:
    world = _World(tmp_path)
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = world.at_step("test.hooked")
    _forget_targets(world, chunk_id)
    records = world.hub.default_adapter(IReadRepositoryRecordRepository)
    authoring = world.hub.default_adapter(ConfigAuthoring)
    record = records.list_all(include_retired=False)[0]
    record = authoring.edit_repository(record, RepositoryEdit(history=RepositoryHistory.LINEAR), OP)
    world.hub.clock.advance(timedelta(seconds=1))
    authoring.retire_repository(record, OP)

    world.tick()

    with world.hub.engine.begin() as conn:
        captured = conn.execute(
            hub_scoped(
                select(s.chunk_repository_targets.c.history).where(s.chunk_repository_targets.c.chunk_id == chunk_id)
            )
        ).scalar_one()
        conn.execute(
            hub_scoped(
                update(s.repositories)
                .where(s.repositories.c.repository_id == record.repository_id)
                .values(history="any")
            )
        )
    assert captured == "linear"
    world.hub.clock.advance(timedelta(seconds=31))
    world.tick()
    assert [visit.resolution.targets[0].history for visit in visits] == ["linear", "linear"]


def test_concurrent_capture_of_different_history_retries_before_submission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = world.at_step("test.hooked")
    _forget_targets(world, chunk_id)
    records = world.hub.default_adapter(IReadRepositoryRecordRepository)
    authoring = world.hub.default_adapter(ConfigAuthoring)
    record = records.list_all(include_retired=False)[0]
    record = authoring.edit_repository(record, RepositoryEdit(history=RepositoryHistory.LINEAR), OP)
    world.hub.clock.advance(timedelta(seconds=1))
    authoring.retire_repository(record, OP)
    original = ChunkTargetCapture.capture
    attempts: list[str] = []

    def capture(
        self: ChunkTargetCapture,
        chunk_id: str,
        targets: Iterable[BranchTarget],
        *,
        at: datetime,
        transaction: LockedTransaction,
    ) -> dict[RepositoryId, BranchTarget]:
        used = list(targets)
        attempts.append(used[0].history)
        if len(attempts) == 1:
            original(self, chunk_id, [replace(used[0], history="single-commit")], at=at, transaction=transaction)
        return original(self, chunk_id, used, at=at, transaction=transaction)

    monkeypatch.setattr(ChunkTargetCapture, "capture", capture)
    world.tick()
    world.hub.flow_driver.wake()
    world.tick()

    assert attempts[:2] == ["linear", "single-commit"]
    assert [visit.resolution.targets[0].history for visit in visits] == ["single-commit"]
