"""The environment a launched worker and a launched check really see, over a composed runner, and that a judge and a
resumed session are launched under the same mark — each as the hub's answer for the flag leaves it."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.child_launch import wait_for_exit
from tests.support.composed_host import build_host_process, host_runners
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, TEST_WORKSPACE_ID, write_minimal_host
from tests.support.host_seed import seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
)
from winter_fleet.foundation.clock import FixedClock, SystemClock
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import QueueEntry
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.lifecycle.dormant import DormantSession
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.loop.steps import Advance, Fill
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore

_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
_REMOVED = ("WH_TOKEN", "WH_URL", "WH_TENANT", "BZ_HUB_URL", "BZ_HUB_TENANT")
#: Only a name an operator may state reaches a child today; the hub credential is refused in the worker's own layer.
_STATED = _REMOVED[1:]


def _seen(text: str) -> dict[str, str]:
    lines = (line.partition("=") for line in text.splitlines())
    return {name: value for name, _, value in lines if name in ("WR_FLEET", "KEPT", *_REMOVED)}


@pytest.mark.parametrize("marked", [False, True])
def test_a_launched_worker_and_a_launched_check_see_the_step_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    for name in ("WH_URL", "WH_TENANT", "KEPT"):
        monkeypatch.setenv(name, "inherited")
    workdir, binary, url = tmp_path / "work", tmp_path / "worker", f"sqlite:///{tmp_path / 'runner.db'}"
    workdir.mkdir()
    binary.write_text(f"#!/bin/sh\nenv > {workdir}/staged && mv {workdir}/staged {workdir}/captured\n")
    binary.chmod(0o755)
    write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        workspace=f'root = "{workdir}"',
        runner=f'[runner.claude_code]\nbinary = "{binary}"\n[runner.worker]\n'
        'env_passthrough = ["WH_URL", "WH_TENANT", "KEPT"]\n'
        'env = {BZ_HUB_URL = "overlay", BZ_HUB_TENANT = "overlay"}\n',
    )
    host = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, _NOW)
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    stepper = stepper_of(host_runners(graph)[0])
    try:
        ctx = stepper._context()  # pyright: ignore[reportPrivateUsage]
        ctx.flags.apply_fleet_answer({"agent-access": marked})
        ctx.stores.environments.record_binding(
            chunk_id="ch_1",
            environment_id="e1",
            workdir=str(workdir),
            workspace_id=TEST_WORKSPACE_ID,
            bound_at=ctx.clock.now(),
        )
        envelope = make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])
        Spawner(ctx).enter_node("ch_1", envelope, [AcquiredEnvironment("e1", str(workdir))], via="test")
        lease = ctx.stores.lease_record.active_lease_for_chunk("ch_1")
        assert lease is not None and lease.pid is not None
        deadline = time.monotonic() + 10
        while not (workdir / "captured").exists():
            assert time.monotonic() < deadline
            time.sleep(0.01)
        wait_for_exit(lease.pid)
        assert ctx.check_runner is not None
        check = ctx.check_runner.run("env", str(workdir), 30)
    finally:
        stepper.close()
        graph.close()

    worker = _seen((workdir / "captured").read_text())
    inherited = {"WH_URL": "inherited", "WH_TENANT": "inherited", "KEPT": "inherited"}
    if marked:
        assert worker == _seen(check.output_tail) == {"WR_FLEET": "1", "KEPT": "inherited"}
    else:
        assert worker == {**inherited, "BZ_HUB_URL": "overlay", "BZ_HUB_TENANT": "overlay"}
        assert _seen(check.output_tail) == inherited


@pytest.mark.parametrize("marked", [False, True])
def test_a_worker_its_resume_and_its_judge_launch_under_the_flag_as_it_stands(tmp_path: Path, marked: bool) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    hub, provider = FakeHub(), FakeProvider({"e1": "/ws/e1"})
    envelope = make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", envelope)
    hub.envelopes["ch_1"] = envelope
    harness = FakeHarness(handle=WorkerHandle("sess-1", 100, "t100", 100), verdict="pass")
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=FakeProbe(),
        clock=FixedClock(_NOW + timedelta(minutes=1)),
    )
    ctx.flags.apply_fleet_answer({"agent-access": marked})

    Fill(ctx).run()
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None
    DormantSession(ctx, lease).resume_on_unmet_produces("continue", store.bindings_for_chunk("ch_1"))
    Advance(ctx).run()

    assert (len(harness.spawns), len(harness.resumed), len(harness.judged)) == (1, 1, 1)
    assert harness.launched_marked == [marked] * 3
