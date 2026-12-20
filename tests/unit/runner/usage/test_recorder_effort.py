"""``UsageRecorder`` stamps each sample with the effort its own invocation was launched at, asked of the binding that
launched it: the worker's and the judge's are resolved apart, and the stored row and the outbound payload agree."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    SqlAlchemyRunnerStore,
    make_store,
    make_usage_recorder,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import USAGE_RECORDED
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.usage import UsageSample
from winter_fleet.runner.leases.internal.worker_stdout_files import WorkerStdoutFiles
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.store.schema import usage_facts
from winter_fleet.runner.usage.recorder import UsageRecorder

_NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
_HANDLE = WorkerHandle(session_id="sess-a", pid=1, process_start_time="t", pgid=1)


def _sample(kind: UsageKind) -> UsageSample:
    return UsageSample(
        kind=kind,
        model="m",
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=0.1,
    )


class _SendsNoEffort(FakeHarness):
    """A binding whose launch carries no effort for this lease — OpenCode 2 with no resolvable model."""

    def launched_effort(self, model: str | None, effort: str | None) -> str | None:
        return None


def _registry(harness: FakeHarness) -> HarnessRegistry:
    return HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness, transcript_source=harness.transcript_source())}
    )


def _recorder(tmp_path: Path, *, judge: FakeHarness) -> tuple[UsageRecorder, SqlAlchemyRunnerStore]:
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
                created_at=_NOW,
                resolved_effort="high",
            )
        )
    )
    store.record_spawn(
        "lease_1",
        pid=1,
        process_start_time="1",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    stdout = tmp_path / "stdout"
    stdout.mkdir()
    (stdout / "lease_1.1.stdout").write_text("<envelope>")
    worker = FakeHarness(handle=_HANDLE, verdict=None, usage=_sample("spawn"))
    registries = {False: _registry(worker), True: _registry(judge)}

    def by_invocation(lease_id: str, generation: int, is_judge: bool) -> HarnessRegistry:
        del lease_id, generation
        return registries[is_judge]

    recorder = replace(
        make_usage_recorder(store, FixedClock(_NOW)),
        worker_files=WorkerStdoutFiles(str(stdout), store),
        invocation_registry=by_invocation,
    )
    return recorder, store


def test_the_worker_and_the_judge_each_store_and_ship_their_own_launched_effort(tmp_path: Path) -> None:
    judge = _SendsNoEffort(handle=_HANDLE, verdict=None, usage=_sample("judge"))
    recorder, store = _recorder(tmp_path, judge=judge)
    lease = store.active_lease("lease_1")
    assert lease is not None

    recorder.record_attempt(lease, [], judge_output="<judged output>")

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'runner.db'}")
    with engine.connect() as conn:
        rows = conn.execute(
            sa.select(usage_facts.c.kind, usage_facts.c.effort)
            .where(usage_facts.c.runner_id == FIXTURE_RUNNER_ID)
            .order_by(usage_facts.c.id)
        ).all()
    engine.dispose()
    assert [tuple(r) for r in rows] == [("spawn", "high"), ("judge", None)]
    payloads = [json.loads(b.payload) for b in store.pending_outbound() if b.kind == USAGE_RECORDED]
    assert [(p["kind"], p["effort"]) for p in payloads] == [("spawn", "high"), ("judge", None)]
