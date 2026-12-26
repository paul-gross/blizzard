"""A migrated chunk reclaimed by a fresh runner mints above the hub epoch floor.

A fresh runner's local epoch floor is 0, while the chunk's hub-side history carries
epochs > 0 from the source graph; the mint floor seeds from ``max(local,
envelope.epoch)`` so a freshly-claimed migrated chunk always mints strictly higher.
Driven at the component tier over the real hub app and the real FILL step, no fake hub."""

from __future__ import annotations

from pathlib import Path

from tests.support.child_launch import CHECKS
from tests.support.marks import mark_reports
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    REGISTERED_AT,
    FakeHarness,
    FakeProbe,
    FakeProvider,
    FakeWorktreeGit,
    fixed_hub_token,
    fleet_flags,
    make_host_stores,
    make_session_resolver,
    make_store,
    make_stores,
    make_usage_recorder,
    matched_verdict,
    registered_identity,
    serving,
    single_workspace,
)
from tests.support.runner_units import pause_service_over, record_served_answer
from tests.support.scaffolding import RunnerFleetClient, build_hub, default_project, ingest, report_lease
from winter_fleet.hub.domain.tenancy.administration import DEFAULT_PROJECT_SLUG
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.hub.chunk_status_cache import ReadThroughChunkViews
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.hub.internal.http_hub import HttpHubClient
from winter_fleet.runner.hub.served_projects import ServedProject
from winter_fleet.runner.leases.internal.worker_stdout_files import WorkerStdoutFiles
from winter_fleet.runner.lifecycle.drain import OutboundDrain
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease
from winter_fleet.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from winter_fleet.runner.lifecycle.session import HarnessSelector
from winter_fleet.runner.lifecycle.shell_runs import ShellRuns
from winter_fleet.runner.loop.context import LoopConfig, LoopContext
from winter_fleet.runner.loop.steps import Fill
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs

_POINTER = {"source": "default", "ref": "112"}
_HANDLE = WorkerHandle(session_id="sess-fresh", pid=200, process_start_time="start-200", pgid=200)

# The source graph, named `default-delivery` so `ensure_default` resolves the ingested
# chunk here; its single `build` node migrates to `triage-delivery` rather than in place.
_SOURCE_YAML = """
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
        migrate:
          description: Hand the chunk to the triage-delivery graph.
          to: graph:triage-delivery
"""

# The TARGET graph a migration re-pins onto. Its own `build` name-matches the source's, so
# the migration lands the re-queued chunk on it (name-match-else-entry, #90).
_TARGET_YAML = """
name: triage-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change under the new graph.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: done
"""


def test_migrated_chunk_reclaimed_by_a_fresh_runner_mints_above_the_hub_floor(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    # Mint the target first, so the source's cross-graph choice resolves at mint time.
    target = hub.client.post("/api/graphs", json={"definition_yaml": _TARGET_YAML})
    assert target.status_code == 201, target.text
    target_graph_id = target.json()["graph_id"]
    assert hub.client.post("/api/graphs", json={"definition_yaml": _SOURCE_YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])  # pins to `default-delivery` (the source above), promoted

    # --- Runner A drives the chunk through the SOURCE graph and migrates it -------------------
    claim_a = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e1"]},
    )
    assert claim_a.status_code == 201, claim_a.text
    source_build_id = claim_a.json()["envelope"]["node"]["node_id"]

    # Two spawns of `build` (a retry re-mint) seed the hub history at epoch 1 then 2 — the
    # prior-graph epochs a migration carries forward. N is the chunk's hub-side latest epoch.
    n = 2
    report_lease(hub, chunk_id, epoch=1, seq=1, runner_id="r1")
    report_lease(hub, chunk_id, epoch=n, seq=2, runner_id="r1")

    migrate = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "migrate", "epoch": n, "runner_id": "r1", "from_node_id": source_build_id, "artifacts": []},
    )
    assert migrate.status_code == 200, migrate.text
    assert migrate.json()["outcome"] == "migrated", migrate.text
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["graph_id"] == target_graph_id, "the chunk was not re-pinned to the target graph"
    assert detail["status"] == "ready", "the migration did not re-queue the chunk for a fresh claim"

    # AC #1: the hub-supplied floor is on the claim/envelope wire — the hub's latest epoch
    # (N) carried across the migration, even though the target graph has minted no lease.
    assert hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["epoch"] == n

    # --- A FRESH runner (r2, empty local store) reclaims via a REAL FILL tick -----------------
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    assert store.latest_epoch(chunk_id) == 0, "the fresh runner store must carry no local history"
    provider = FakeProvider({"e9": "/ws/e9"})
    assert hub.app is not None
    # r2 presents its own token, so the hub resolves the reclaim to r2, not to r1.
    _hub_client = HttpHubClient(
        RunnerFleetClient(hub.app, process=hub.process, tenant=hub.tenant, default_runner_id="r2")
    )
    harness = FakeHarness(handle=_HANDLE, verdict=None)
    _harnesses = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=harness.transcript_source())}
    )
    # The hub serves the runner its tenant's default project; the runner holds that answer as a registration records it.
    store.record_runner_identity(RunnerIdentity(store.connections.runner_id or "", "runner", REGISTERED_AT))
    record_served_answer(
        store, [ServedProject(DEFAULT_PROJECT_SLUG, project_id=default_project(hub.engine))], at=REGISTERED_AT
    )
    ctx = LoopContext(
        flags=fleet_flags(),
        shell_runs=ShellRuns(CHECKS),
        marks=mark_reports(),
        stores=make_stores(store),
        host_stores=make_host_stores(store),
        clock=hub.clock,
        hub=_hub_client,
        token_identity=_hub_client,
        identity_verdict=matched_verdict(),
        hub_token=fixed_hub_token(),
        chunk_views=ReadThroughChunkViews(_hub_client),
        workspaces=single_workspace(provider),
        process=FakeProbe(alive={(200, "start-200")}),
        worktree_git=FakeWorktreeGit(),
        config=LoopConfig(
            runner_name="r2", runner_id=FIXTURE_RUNNER_ID, bindings=serving(project=DEFAULT_PROJECT_SLUG), agents=1
        ),
        identity=registered_identity("r2", "r2"),
        worker_files=WorkerStdoutFiles("", store),
        elicitation_files=ElicitationFiles(str(tmp_path / "elicit")),
        worker_scratch=WorkerScratchDirs(""),
        usage=make_usage_recorder(store, hub.clock),
        sessions=make_session_resolver(store),
        harness_selector=HarnessSelector(harnesses=_harnesses),
        env_release=EnvironmentRelease(
            environments=store,
            clock=hub.clock,
            workspaces=single_workspace(provider),
        ),
        harnesses=_harnesses,
        pause=pause_service_over(store, hub.clock),
    )
    Fill(ctx).run()

    # AC #2/#3: the fresh runner had NO local history (floor 0) yet minted strictly above the
    # hub floor — `max(0, N) + 1 == N + 1`.
    lease = store.active_lease_for_chunk(chunk_id)
    assert lease is not None, "the FILL tick minted no lease for the reclaimed chunk"
    assert lease.epoch == n + 1, f"expected mint at hub-floor+1 ({n + 1}), got {lease.epoch}"
    assert store.latest_epoch(chunk_id) == n + 1

    # Report the freshly-minted lease up through the real store-and-forward buffer, so the hub
    # learns the raised floor (N+1) the fence below consumes.
    OutboundDrain(ctx).run()

    # AC #4: a completion at the old epoch (N), now below the fresh lease's floor, is
    # rejected. It rides the target `build` node so it reaches the epoch fence itself.
    late = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": n, "runner_id": "r2", "from_node_id": lease.node_id, "artifacts": []},
    )
    assert late.status_code == 200, late.text
    body = late.json()
    assert body["outcome"] == "failure", body
    assert "stale epoch" in body["detail"], body

    # Nothing was resurrected: the chunk stays with runner r2's fresh route, never re-derived
    # back to `ready` by the stale write.
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "running"
    assert detail["route"] is not None and detail["route"]["runner_id"] == "r2"
