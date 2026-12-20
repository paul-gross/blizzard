"""One incarnation of the isolated shell runner. Only the hub, route and workspace are fixtures."""

from __future__ import annotations

import json
import os
import shlex
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from tests.support.child_launch import inspection
from tests.support.runner_fakes import (
    FIXTURE_PROJECT_ID,
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.runner_resume_world import running_chunk
from winter_fleet.foundation.crash import ENV_CRASH_POINT, CrashPoint
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.check_plan import Candidate, Plan, PlanRequest
from winter_fleet.runner.hub.client import FactPushAck, PushedFact
from winter_fleet.runner.lifecycle import shell_crash
from winter_fleet.runner.lifecycle.drain import OutboundDrain
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.loop.steps import Advance, Reap
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs

CHUNK = "ch_shell"


class ShellHub(FakeHub):
    """The answered requests survive runner death, including a rejected seq that never advanced the watermark."""

    def __init__(self, root: Path, point: str) -> None:
        super().__init__()
        self.root = root
        self.point = point
        self.chunks[CHUNK] = replace(running_chunk(CHUNK, runner_id=FIXTURE_RUNNER_ID), route_id="route_shell")
        envelope = make_envelope(
            CHUNK,
            "verify",
            node_id="nd_verify",
            choices=[("pass", "green"), ("fail", "red")],
            checks=["first", "last"],
            produces=["check-report"],
            retries_max=1,
            session=SessionMode.RESUME,
        )
        self.envelopes[CHUNK] = replace(
            envelope, node=replace(envelope.node, mode="shell"), prompt=None, judgement_prompt=None
        )

    def record(self, file: str, value: object) -> None:
        with (self.root / file).open("a") as journal:
            print(json.dumps(value, sort_keys=True), file=journal)

    def push_facts(self, facts: Sequence[PushedFact]) -> FactPushAck:
        self.record("pushes", [fact.seq for fact in facts])
        if self.point == shell_crash.MINT_RESPONSE.name and facts[0].kind == "lease.minted":
            denied = self.root / "denied"
            if not denied.exists():
                denied.write_text(str(facts[0].seq))
            if facts[0].seq == int(denied.read_text()):
                return FactPushAck(
                    high_water=0, applied=[], already_applied=[], rejected=[facts[0].seq], route_ended=[]
                )
        return super().push_facts(facts)

    def check_plan(self, chunk_id: str, request: PlanRequest) -> Plan:
        self.record("plans", [request.epoch, request.lease_id])
        hold = self.point == shell_crash.ACTIVE_COMMAND.name and request.epoch == 1
        script = Path(__file__).with_name("shell_command.py")
        commands = (
            shlex.join(
                [
                    sys.executable,
                    str(script),
                    str(self.root),
                    str(request.epoch),
                    slug,
                    "hold" if hold and slug == "first" else "run",
                ]
            )
            for slug in ("first", "last")
        )
        return Plan(
            FIXTURE_PROJECT_ID,
            tuple(
                Candidate(slug, cmd, "always", None, (), None)
                for slug, cmd in zip(("first", "last"), commands, strict=True)
            ),
            30,
        )

    def submit_completion(self, chunk_id: str, completion: Completion) -> ApplyReply:
        self.record("submits", asdict(completion))
        accepted = self.root / f"accepted-{completion.epoch}"
        if not accepted.exists():
            accepted.write_text(json.dumps(asdict(completion), sort_keys=True))
        return ApplyReply(outcome=ApplyOutcome.DONE)


def run(root: Path, point: str) -> None:
    store = make_store(f"sqlite:///{root / 'runner.db'}")
    workspace = root / "workspace"
    workspace.mkdir(exist_ok=True)
    provider = FakeProvider({"e1": str(workspace)}, inspection=inspection())
    hub = ShellHub(root, point)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="unexpected", pid=1, process_start_time="1", pgid=1), verdict=None
    )
    ctx = make_context(
        store,
        provider=provider,
        hub=hub,
        harness=harness,
        probe=FakeProbe(),
        worker_scratch=WorkerScratchDirs(str(root / "scratch")),
    )
    if os.getenv(ENV_CRASH_POINT):
        store.record_binding(
            chunk_id=CHUNK,
            environment_id="e1",
            workspace_id="ws1",
            workdir=str(workspace),
            bound_at=ctx.clock.now(),
            project_id=FIXTURE_PROJECT_ID,
        )
        ctx.stores.tokens.set_route_token(CHUNK, token="route", at=ctx.clock.now())
        Spawner(ctx).enter_node(CHUNK, hub.envelopes[CHUNK], provider.acquire(CHUNK, 1, []), via="fill")
        if point == shell_crash.MINT_RESPONSE.name:
            ctx.stores.outbound.enqueue_outbound(
                kind="event.recorded", chunk_id=CHUNK, lease_id=None, payload="{}", created_at=ctx.clock.now()
            )
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        Reap(ctx).run()
        OutboundDrain(ctx).run()
        Advance(ctx).run()
        if not store.active_lease_chunk_ids() and not ctx.stores.outbound.pending_outbound():
            return
        time.sleep(0.05)
    raise AssertionError("shell attempt did not converge")


def main(root: Path, point: str) -> None:
    reached = CrashPoint.reached

    def synchronized(boundary: CrashPoint) -> None:
        # Make the active-command window deterministic: wait for the setsid descendant to hold the lock.
        if boundary is shell_crash.ACTIVE_COMMAND and os.getenv(ENV_CRASH_POINT) == boundary.name:
            deadline = time.monotonic() + 5
            while not (root / "escaped").exists():
                assert time.monotonic() < deadline, "command was not running at the active-command boundary"
                time.sleep(0.01)
        reached(boundary)

    with patch.object(CrashPoint, "reached", synchronized):
        run(root, point)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
