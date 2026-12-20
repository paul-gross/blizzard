"""``UsageRecorder`` prices an unpinned generation from the model its own transcript names:
the observation is asked for only when the lease stamped no model and the
transcripts lane is wired, read once per generation, and handed into both the envelope
parse and the transcript fallback — a pinned lease never pays for the read."""

from __future__ import annotations

import json
from concurrent.futures import Executor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.child_launch import CHILDREN, version_probe
from tests.support.opencode_export_fakes import FakeExporter
from tests.support.repo_files import repo_root
from tests.support.runner_fakes import (
    FakeHarness,
    FakeProbe,
    FakeProvider,
    FakeTranscriptSource,
    SqlAlchemyRunnerStore,
    make_store,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.clock import FixedClock, SystemMonotonicClock
from winter_fleet.foundation.fact_kinds import USAGE_RECORDED
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.opencode.adapter import OpenCodeAdapter
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID
from winter_fleet.runner.harness.opencode.usage.descendant_usage import OpenCodeDescendantUsage
from winter_fleet.runner.harness.opencode.usage.price_cache import OpenCodeModelPrice, OpenCodeRate
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.usage import UsageSample
from winter_fleet.runner.leases.internal.worker_stdout_files import WorkerStdoutFiles
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.transcripts.invocation_boundaries import InvocationBoundaryKind
from winter_fleet.runner.usage.recorder import UsageRecorder

_NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)
_SESSION_ID = "ses_a"
_LUNA_STEP_ESTIMATE = (40 * 0.20 + 8 * 1.20) / 1_000_000


def _usage_payloads(store: SqlAlchemyRunnerStore):
    return [json.loads(b.payload) for b in store.pending_outbound() if b.kind == USAGE_RECORDED]


def _seed_lease(
    store: SqlAlchemyRunnerStore,
    *,
    harness_id: str,
    resolved_model: str | None,
    judge_boundary: bool = False,
    started_at: datetime = _NOW,
) -> None:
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
                resolved_model=resolved_model,
            )
        )
    )
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(harness_id, _SESSION_ID),
        spawned_at=started_at,
    )
    kinds: list[InvocationBoundaryKind] = ["spawn", "judge"] if judge_boundary else ["spawn"]
    for kind in kinds:
        store.record_boundary_open(
            lease_id="lease_1",
            chunk_id="ch_1",
            node_id="nd_build",
            epoch=1,
            generation=1,
            kind=kind,
            start_position=None,
            opened_at=started_at,
        )


class _LunaPriceCatalog:
    def price_for(self, provider: str, model: str) -> OpenCodeModelPrice | None:
        if (provider, model) != ("openai", "gpt-5.6-luna"):
            return None
        return OpenCodeModelPrice(base=OpenCodeRate(input=0.20, output=1.20, cache_read=0.02, cache_write=0.25))


_TOKENS = {"input": 40, "output": 8, "reasoning": 0, "cache": {"read": 0, "write": 0}}

# The invocation's own stdout: a subscription step, so usage is present but unpriced on its own.
_RUN_EVENT_STDOUT = json.dumps(
    {
        "type": "step_finish",
        "sessionID": _SESSION_ID,
        "part": {
            "id": "prt_1",
            "sessionID": _SESSION_ID,
            "messageID": "msg_1",
            "type": "step-finish",
            "reason": "stop",
            "cost": 0,
            "tokens": _TOKENS,
        },
    }
)

# The same step as the session export names it — the only place OpenCode says which model ran.
_EXPORT_LINE = json.dumps(
    {
        "info": {
            "id": "msg_1",
            "sessionID": _SESSION_ID,
            "role": "assistant",
            "providerID": "openai",
            "modelID": "gpt-5.6-luna",
        },
        "parts": [
            {
                "id": "prt_1",
                "sessionID": _SESSION_ID,
                "messageID": "msg_1",
                "type": "step-finish",
                "reason": "stop",
                "cost": 0,
                "tokens": _TOKENS,
            }
        ],
    }
)


def _opencode_recorder(
    spawn_executor: Executor, tmp_path: Path, store: SqlAlchemyRunnerStore, *, transcripts_wired: bool = True
):
    stdout_dir = tmp_path / "stdout"
    stdout_dir.mkdir()
    (stdout_dir / "lease_1.1.stdout").write_text(_RUN_EVENT_STDOUT)
    source = FakeTranscriptSource(lines_by_session={_SESSION_ID: [_EXPORT_LINE]})
    probe = FakeProbe()
    adapter = OpenCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        process=probe,
        monotonic_clock=SystemMonotonicClock(),
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        transcript_source=source,
        price_catalog=_LunaPriceCatalog(),
        versions=version_probe(),
    )
    registry = HarnessRegistry({OPENCODE_HARNESS_ID: HarnessBinding(adapter=adapter, transcript_source=source)})
    recorder = UsageRecorder(
        leases=store,
        usage=store,
        clock=FixedClock(_NOW),
        worker_files=WorkerStdoutFiles(str(stdout_dir), store),
        workspaces=single_workspace(FakeProvider({}), spawn_root="/ws"),
        harnesses=registry,
        invocation_boundaries=store,
        transcripts_wired=transcripts_wired,
    )
    return recorder, source


def test_an_unpinned_opencode_generation_is_priced_from_the_model_its_export_names(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store, harness_id=OPENCODE_HARNESS_ID, resolved_model=None)
    recorder, source = _opencode_recorder(spawn_executor, tmp_path, store)
    lease = store.active_lease("lease_1")
    assert lease is not None

    recorder.record_worker(lease, bindings=[])

    payloads = _usage_payloads(store)
    assert len(payloads) == 1
    assert payloads[0]["model"] == "openai/gpt-5.6-luna"
    assert payloads[0]["input_tokens"] == 40
    assert payloads[0]["cost_usd"] is None
    assert payloads[0]["estimated_cost_usd"] == pytest.approx(_LUNA_STEP_ESTIMATE)
    # The range is read once for the observation, never again for the fallback the
    # envelope parse made unnecessary.
    assert len(source.read_raw_lines_calls) == 1


def test_a_pinned_generation_reads_no_transcript_for_an_observation(tmp_path: Path, spawn_executor: Executor) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store, harness_id=OPENCODE_HARNESS_ID, resolved_model="openai/gpt-5.6-luna")
    recorder, source = _opencode_recorder(spawn_executor, tmp_path, store)
    lease = store.active_lease("lease_1")
    assert lease is not None

    recorder.record_worker(lease, bindings=[])

    payloads = _usage_payloads(store)
    assert len(payloads) == 1
    assert payloads[0]["model"] == "openai/gpt-5.6-luna"
    assert payloads[0]["estimated_cost_usd"] == pytest.approx(_LUNA_STEP_ESTIMATE)
    assert source.read_raw_lines_calls == []


def test_an_unpinned_generation_with_the_lane_unwired_is_never_observed(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store, harness_id=OPENCODE_HARNESS_ID, resolved_model=None)
    recorder, source = _opencode_recorder(spawn_executor, tmp_path, store, transcripts_wired=False)
    lease = store.active_lease("lease_1")
    assert lease is not None

    recorder.record_worker(lease, bindings=[])

    payloads = _usage_payloads(store)
    assert len(payloads) == 1
    assert payloads[0]["model"] == "opencode"
    assert payloads[0]["estimated_cost_usd"] is None
    assert source.read_raw_lines_calls == []


def _fake_recorder(
    tmp_path: Path,
    store: SqlAlchemyRunnerStore,
    harness: FakeHarness,
    source: FakeTranscriptSource,
    *,
    transcripts_wired: bool,
):
    stdout_dir = tmp_path / "stdout"
    stdout_dir.mkdir()
    (stdout_dir / "lease_1.1.stdout").write_text("<envelope>")
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=source)})
    return UsageRecorder(
        leases=store,
        usage=store,
        clock=FixedClock(_NOW),
        worker_files=WorkerStdoutFiles(str(stdout_dir), store),
        workspaces=single_workspace(FakeProvider({}), spawn_root="/ws"),
        harnesses=registry,
        invocation_boundaries=store,
        transcripts_wired=transcripts_wired,
    )


def _sample(kind: UsageKind) -> UsageSample:
    return UsageSample(
        kind=kind,
        model="fake-model",
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=None,
    )


def test_the_judge_sample_is_attributed_to_the_model_its_own_range_names(tmp_path: Path) -> None:
    """`record_attempt` follows the worker's rule over the judge's own boundary-to-tail
    range: the observation rides into the judge's `parse_usage` as `model`."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store, harness_id=CLAUDE_CODE_HARNESS_ID, resolved_model=None, judge_boundary=True)
    handle = WorkerHandle(session_id=_SESSION_ID, pid=100, process_start_time="start-100", pgid=100)
    source = FakeTranscriptSource(lines_by_session={_SESSION_ID: ["a transcript line"]})
    harness = FakeHarness(
        handle=handle,
        verdict="pass",
        usage_by_kind={"spawn": _sample("spawn"), "judge": _sample("judge")},
        transcript_source=source,
        observed_model="claude-observed",
    )
    recorder = _fake_recorder(tmp_path, store, harness, source, transcripts_wired=True)
    lease = store.active_lease("lease_1")
    assert lease is not None

    recorder.record_attempt(lease, bindings=[], judge_output="<judged>")

    # One observation per invocation — the worker's range, then the judge's — each handed
    # into its own `parse_usage` in place of the absent stamp.
    assert harness.usage_models == ["claude-observed", "claude-observed"]
    assert len(harness.observed_model_calls) == 2
    assert len(_usage_payloads(store)) == 2


def test_a_pinned_lease_hands_its_stamp_to_both_samples_without_observing(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(store, harness_id=CLAUDE_CODE_HARNESS_ID, resolved_model="claude-pinned", judge_boundary=True)
    handle = WorkerHandle(session_id=_SESSION_ID, pid=100, process_start_time="start-100", pgid=100)
    source = FakeTranscriptSource(lines_by_session={_SESSION_ID: ["a transcript line"]})
    harness = FakeHarness(
        handle=handle,
        verdict="pass",
        usage_by_kind={"spawn": _sample("spawn"), "judge": _sample("judge")},
        transcript_source=source,
        observed_model="claude-observed",
    )
    recorder = _fake_recorder(tmp_path, store, harness, source, transcripts_wired=True)
    lease = store.active_lease("lease_1")
    assert lease is not None

    recorder.record_attempt(lease, bindings=[], judge_output="<judged>")

    assert harness.usage_models == ["claude-pinned", "claude-pinned"]
    assert harness.observed_model_calls == []
    assert source.read_raw_lines_calls == []


def test_an_opencode_generation_records_its_descendant_sessions_steps_in_the_one_fact(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    capture = repo_root() / "src/winter_fleet/runner/harness/contracts/opencode/1.18.32"
    child = "ses_f6070f70bffeyvhNqEiKNcjN1F"
    exporter = FakeExporter(
        {
            "ses_f607309eaffeslYGcw3HSov58q": (capture / "root_export.json").read_text(),
            child: (capture / f"child_{child}.json").read_text(),
        }
    )
    stdout_dir = tmp_path / "stdout"
    stdout_dir.mkdir()
    generation = (capture / "run_generation_1.jsonl").read_text()
    (stdout_dir / "lease_1.1.stdout").write_text(generation)
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_lease(
        store,
        harness_id=OPENCODE_HARNESS_ID,
        resolved_model="openai/gpt-5.6-sol",
        started_at=datetime.fromtimestamp(1789383200, UTC),
    )
    probe = FakeProbe()
    adapter = OpenCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        process=probe,
        monotonic_clock=SystemMonotonicClock(),
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        descendant_usage=OpenCodeDescendantUsage(exporter),
        versions=version_probe(),
    )
    source = FakeTranscriptSource(lines_by_session={})
    registry = HarnessRegistry({OPENCODE_HARNESS_ID: HarnessBinding(adapter=adapter, transcript_source=source)})
    recorder = UsageRecorder(
        leases=store,
        usage=store,
        clock=FixedClock(datetime.fromtimestamp(1789384700, UTC)),
        worker_files=WorkerStdoutFiles(str(stdout_dir), store),
        workspaces=single_workspace(FakeProvider({}), spawn_root="/ws"),
        harnesses=registry,
        invocation_boundaries=store,
        transcripts_wired=True,
    )
    lease = store.active_lease("lease_1")
    assert lease is not None

    recorder.record_worker(lease, bindings=[])

    [payload] = _usage_payloads(store)
    solo = OpenCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        process=probe,
        monotonic_clock=SystemMonotonicClock(),
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    )
    root_steps = solo.parse_usage(generation, "spawn")
    assert root_steps is not None
    assert payload["input_tokens"] > root_steps.input_tokens
    assert exporter.calls == ["ses_f607309eaffeslYGcw3HSov58q", child]


def test_interrupted_task_is_charged_once_across_recording_replay_and_resume(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    from tests.support.opencode_subagent_events import opencode_events, opencode_session, opencode_task, step

    def at(ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000, UTC)

    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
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
                created_at=at(900),
                resolved_model="openai/root",
            )
        )
    )
    root = opencode_session(
        "root", None, [("m1", 1_100, "root", [opencode_task("t1", "root", "m1", "child", 1_200, None)])]
    )
    child = opencode_session(
        "child",
        "root",
        [
            ("c1", 1_300, "child", [step("cs1", "child", "c1", 20)]),
            ("during-judge", 1_475, "child", [step("cs-judge", "child", "during-judge", 99)]),
            ("c2", 1_700, "child", [step("cs2", "child", "c2", 30)]),
            ("c3", 2_300, "child", [step("cs3", "child", "c3", 700)]),
        ],
    )
    exporter = FakeExporter({"root": root, "child": child})
    probe = FakeProbe()
    adapter = OpenCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        process=probe,
        monotonic_clock=SystemMonotonicClock(),
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        descendant_usage=OpenCodeDescendantUsage(exporter),
        versions=version_probe(),
    )
    registry = HarnessRegistry({OPENCODE_HARNESS_ID: HarnessBinding(adapter=adapter)})
    stdout_dir = tmp_path / "stdout"
    stdout_dir.mkdir()
    (stdout_dir / "lease_1.1.stdout").write_text(
        opencode_events([step("rs1", "root", "m0", 3)], root="root", stamp=1_000)
    )
    (stdout_dir / "lease_1.2.stdout").write_text(
        opencode_events(
            [
                opencode_task("t2", "root", "m2", "child", 1_600, 2_000),
                step("rs2", "root", "m2", 4),
            ],
            root="root",
            stamp=1_900,
        )
    )

    def record(now_ms: int) -> None:
        recorder = UsageRecorder(
            leases=store,
            usage=store,
            clock=FixedClock(at(now_ms)),
            worker_files=WorkerStdoutFiles(str(stdout_dir), store),
            workspaces=single_workspace(FakeProvider({}), spawn_root="/ws"),
            harnesses=registry,
            invocation_boundaries=store,
        )
        lease = store.active_lease("lease_1")
        assert lease is not None
        recorder.record_worker(lease, bindings=[])

    store.record_spawn(
        "lease_1",
        pid=1,
        process_start_time="p1",
        session=SessionReference(OPENCODE_HARNESS_ID, "root"),
        spawned_at=at(900),
    )
    store.record_boundary_open(
        lease_id="lease_1",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        generation=1,
        kind="spawn",
        start_position=None,
        opened_at=at(900),
    )
    store.record_boundary_open(
        lease_id="lease_1",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        generation=1,
        kind="judge",
        start_position="after-worker",
        opened_at=at(1_450),
    )
    record(1_500)
    record(1_500)  # recorder reconstruction/restart replays the identical fact
    store.record_spawn(
        "lease_1",
        pid=2,
        process_start_time="p2",
        session=SessionReference(OPENCODE_HARNESS_ID, "root"),
        spawned_at=at(1_550),
    )
    store.record_boundary_open(
        lease_id="lease_1",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        generation=2,
        kind="resume",
        start_position="after-first",
        opened_at=at(1_550),
    )
    record(2_050)
    payloads = _usage_payloads(store)
    assert [row["input_tokens"] for row in payloads] == [23, 34]
