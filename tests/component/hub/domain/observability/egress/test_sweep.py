"""The egress export sweep — closed steps and usage driven through the hub's real routes,
written one ``sweep()`` at a time against a fixed clock, to the in-memory writer and to a real directory."""

from __future__ import annotations

import gzip
import json
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pytest
import sqlalchemy as sa
from fastapi import FastAPI

from tests.support.egress_world import (
    _SEQ,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.egress_world
    SETTLED,
    _push_usage,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.egress_world
    closed_step,
    egress_cursor_rows,
    egress_hub,
    egress_rows,
    egress_store,
    egress_sweep,
    graph_node_id,
    home_project,
    kinds,
    project_of,
)
from tests.support.hub_event_rows import hub_event_detail, hub_event_rows, hub_events_of
from tests.support.scaffolding import (
    HubHarness,
    InMemoryEgressWriter,
    added_runner,
    count_queries,
    count_rows_read,
    default_tenant,
    egress_sweep_of,
    hub_level_connections,
    hub_scoped,
    hub_store_connections,
    ingest,
    seed_project,
    seed_runner,
)
from tests.support.trace_hub import claim, pass_build, seed_open_tenant_chunk, trace_store
from winter_fleet.foundation.lane_retry import BACKOFF_CAP
from winter_fleet.hub import app as hub_app
from winter_fleet.hub.app import Sweep
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.observability.egress.boot import EgressBoot
from winter_fleet.hub.domain.observability.egress.config import EgressConfig
from winter_fleet.hub.domain.observability.egress.event_rows import export_paths
from winter_fleet.hub.domain.observability.egress.ports import (
    DatasetSchema,
    EgressBatch,
    EgressFailure,
    EgressFailureCause,
    EgressPass,
    FilesWritten,
    IEgressWriter,
    ManifestCommitted,
    PlacedFile,
)
from winter_fleet.hub.domain.observability.egress.repository import EgressCheckpoint, EventsPosition, UsagePosition
from winter_fleet.hub.domain.observability.egress.reset import plan_reset
from winter_fleet.hub.domain.observability.egress.rows import ExportedInvocation, ExportedStep
from winter_fleet.hub.domain.observability.egress.schema import EVENTS_SCHEMA, INVOCATIONS_SCHEMA, STEPS_SCHEMA
from winter_fleet.hub.domain.observability.hub_events import HubEventKind, HubEventLogService
from winter_fleet.hub.domain.observability.tracing.facts import StepFacts
from winter_fleet.hub.domain.observability.tracing.repository import ClosingCandidates, IReadTraceSteps, TraceCheckpoint
from winter_fleet.hub.egress.factory import EgressUnavailable
from winter_fleet.hub.egress.internal.ndjson import NdjsonEgressWriter
from winter_fleet.hub.egress.writer import EgressWriterSettings
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.internal import corpus_rows
from winter_fleet.hub.store.internal.egress_store import EgressStore
from winter_fleet.hub.store.internal.hub_scoped_reads import build_hub_scoped_reads

_LOW_DISK = EgressFailure(EgressFailureCause.LOW_DISK, "low", free_bytes=5, required_bytes=10)
_IO = EgressFailure(EgressFailureCause.IO_ERROR, "no such directory")


def _lines(path: Path) -> list[str]:
    with gzip.open(path, "rt") as handle:
        return handle.read().splitlines()


def _app(hub: HubHarness) -> FastAPI:
    assert hub.app is not None
    return hub.app


def _tenant_name(hub: HubHarness) -> str | None:
    return hub.resolve_hub(OpenTenants).name(default_tenant(hub.engine))


def _tenant_of(row: dict[str, object]) -> tuple[object, object]:
    return (row["tenant_id"], row["tenant_name"])


def _anchored(hub: HubHarness, writer: IEgressWriter, config: EgressConfig = SETTLED) -> None:
    egress_sweep(hub, writer, config).sweep()


def test_no_directory_yields_no_sweep_and_writes_no_cursor_row(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    closed_step(hub, graph, 1)

    assert egress_sweep_of(hub) is None
    assert hub.process.resolver.get(EgressBoot).rejected is None
    assert [s.logger_name for s in Sweep.all(_app(hub)) if "egress" in s.logger_name] == []
    assert egress_cursor_rows(hub) == 0


def test_a_directory_yields_the_sweep_and_the_first_pass_writes_only_the_anchor(tmp_path: Path) -> None:
    config = EgressConfig(directory=tmp_path / "out", settle_seconds=300)
    hub, graph = egress_hub(tmp_path, config)
    closed_step(hub, graph, 1)  # closed before the export was on
    assert [s.logger_name for s in Sweep.all(_app(hub)) if "egress" in s.logger_name] == ["winter_fleet.hub.egress"]
    writer = InMemoryEgressWriter()

    egress_sweep(hub, writer, config).sweep()

    anchor = hub.clock.now() - timedelta(seconds=300)
    steps = egress_store(hub).newest_cursor("steps")
    invocations = egress_store(hub).newest_cursor("invocations")
    assert steps is not None
    assert invocations is not None
    assert steps.step is not None
    assert steps.step.at == anchor
    assert steps.usage == invocations.usage == UsagePosition(anchor)
    assert invocations.step is None
    assert (steps.row_count, invocations.row_count) == (0, 0)
    events = egress_store(hub).newest_cursor("events")
    assert events is not None
    assert (events.events, events.step) == (EventsPosition(anchor), None)
    assert writer.batches == []
    egress_sweep(hub, writer, config).sweep()
    assert writer.batches == []
    assert egress_cursor_rows(hub) == 3


def test_a_pass_writes_steps_and_invocations_and_advances_each_cursor_after_its_manifest(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    seen: list[tuple[int, int]] = []

    class Watching(InMemoryEgressWriter):
        def commit_pass(
            self, egress_pass: EgressPass, placed: Sequence[PlacedFile]
        ) -> ManifestCommitted | EgressFailure:
            # The manifest is being written: this dataset's cursor has not moved yet.
            seen.append((egress_cursor_rows(hub), len(self.manifests)))
            return super().commit_pass(egress_pass, placed)

    writer = Watching()
    _anchored(hub, writer)
    chunk_id = closed_step(hub, graph, 1, usage=2)

    egress_sweep(hub, writer).sweep()

    assert [r["chunk_id"] for r in egress_rows(writer, "steps")] == [chunk_id]
    assert [r["usage_id"] for r in egress_rows(writer, "invocations")] == [1, 2]
    step = egress_rows(writer, "steps")[0]
    assert step["invocations"] == 2
    assert step["cost_billed_usd"] == Decimal("1.000000000")
    # steps wrote first: invocations' commit already saw steps' cursor row, and neither had advanced before its own.
    assert seen == [(3, 0), (4, 1)]
    steps = egress_store(hub).newest_cursor("steps")
    assert steps is not None
    assert (steps.row_count, len(steps.files)) == (1, 2)
    assert steps.files[-1].startswith("_manifests/")
    invocations = egress_store(hub).newest_cursor("invocations")
    assert invocations is not None
    assert invocations.row_count == 2
    assert (
        invocations.usage == UsagePosition(hub.clock.now() - timedelta(seconds=0), 2) or invocations.usage.usage_id == 2
    )


def test_each_open_tenants_rows_are_exported_hydrated_in_their_own_tenant(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    chunk_id = closed_step(hub, graph, 1)
    closed = hub.clock.now()
    seed_open_tenant_chunk(hub, "ten_other", "ch_other", closed)
    hub.clock.advance(timedelta(seconds=3))

    egress_sweep(hub, writer).sweep()

    assert [(r["chunk_id"], r["graph_id"]) for r in egress_rows(writer, "steps")] == [
        (chunk_id, graph.graph_id),
        ("ch_other", "gr_ten_other"),
    ]
    assert [r["chunk_id"] for r in egress_rows(writer, "invocations")] == [chunk_id, "ch_other"]
    assert [r["chunk_id"] for r in egress_rows(writer, "events")] == ["ch_other"]
    home = (default_tenant(hub.engine), _tenant_name(hub))
    assert [_tenant_of(r) for r in egress_rows(writer, "steps")] == [home, ("ten_other", "ten_other")]
    assert [_tenant_of(r) for r in egress_rows(writer, "invocations")] == [home, ("ten_other", "ten_other")]
    assert [_tenant_of(r) for r in egress_rows(writer, "events")] == [("ten_other", "ten_other")]
    other_project = ("proj_ten_other", "default", "Default")
    assert [project_of(r) for r in egress_rows(writer, "steps")] == [home_project(hub), other_project]
    assert [project_of(r) for r in egress_rows(writer, "invocations")] == [home_project(hub), other_project]
    assert [(r["record_type"], project_of(r)) for r in egress_rows(writer, "events")] == [("dropped", other_project)]
    steps, invocations, events = (egress_store(hub).newest_cursor(d) for d in ("steps", "invocations", "events"))
    assert steps is not None and steps.step is not None
    assert invocations is not None
    assert events is not None and events.events is not None
    other_step_closed = closed + timedelta(seconds=1)
    assert steps.step.at > closed + timedelta(seconds=2)
    assert steps.usage.recorded_at == invocations.usage.recorded_at == events.events.at == other_step_closed


def test_rows_land_in_the_partition_of_their_own_time(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    first = closed_step(hub, graph, 1)
    hub.clock.advance(timedelta(days=1))
    second = closed_step(hub, graph, 2)

    egress_sweep(hub, writer).sweep()

    by_partition = {(b.schema.name, str(b.partition)): [r.values["chunk_id"] for r in b.rows] for b in writer.batches}
    assert by_partition[("steps", "2026-07-13")] == [first]
    assert by_partition[("steps", "2026-07-14")] == [second]
    assert {k for k in by_partition if k[0] == "invocations"} == {
        ("invocations", "2026-07-13"),
        ("invocations", "2026-07-14"),
    }


def test_a_row_inside_the_settle_window_waits_until_it_has_stood_the_full_window(tmp_path: Path) -> None:
    config = EgressConfig(directory=Path("unused"), settle_seconds=300)
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer, config)
    closed_step(hub, graph, 1)  # usage recorded at +0s, the step closed at +5s

    hub.clock.advance(timedelta(seconds=294))
    egress_sweep(hub, writer, config).sweep()
    assert writer.batches == []

    hub.clock.advance(timedelta(seconds=5))
    egress_sweep(hub, writer, config).sweep()
    assert (len(egress_rows(writer, "steps")), len(egress_rows(writer, "invocations"))) == (0, 1)

    hub.clock.advance(timedelta(seconds=1))
    egress_sweep(hub, writer, config).sweep()
    assert len(egress_rows(writer, "steps")) == 1


def test_batch_limit_bounds_a_pass_and_later_passes_take_the_rest_in_order(tmp_path: Path) -> None:
    config = EgressConfig(directory=Path("unused"), settle_seconds=0, batch_limit=1)
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer, config)
    closed_step(hub, graph, 1, usage=2)
    closed_step(hub, graph, 2)

    for _ in range(6):
        egress_sweep(hub, writer, config).sweep()

    assert sorted(int(str(r["usage_id"])) for r in egress_rows(writer, "invocations")) == [1, 2, 3]
    assert len(egress_rows(writer, "steps")) == 2


def _int(value: object) -> int:
    assert isinstance(value, int)
    return value


def _decimal(value: object) -> Decimal:
    assert isinstance(value, Decimal)
    return value


def test_late_usage_writes_its_step_again_and_the_newest_copy_agrees_with_its_invocations(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    chunk_id = closed_step(hub, graph, 1)
    egress_sweep(hub, writer).sweep()
    assert [r["invocations"] for r in egress_rows(writer, "steps")] == [1]

    hub.clock.advance(timedelta(hours=3))
    _push_usage(hub, chunk_id, graph_node_id(graph), cost=0.25, late=True)  # forwarded after the step was written
    egress_sweep(hub, writer).sweep()

    copies = [r for r in egress_rows(writer, "steps") if r["chunk_id"] == chunk_id]
    assert [c["invocations"] for c in copies] == [1, 2]
    newest = max(copies, key=lambda c: str(c["exported_at"]))
    invoked = [r for r in egress_rows(writer, "invocations") if r["chunk_id"] == chunk_id]
    assert newest["invocations"] == len(invoked)
    for column in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_create_tokens"):
        assert newest[column] == sum(_int(r[column]) for r in invoked)
    assert newest["cost_billed_usd"] == sum((_decimal(r["cost_billed_usd"]) for r in invoked), Decimal(0))
    assert newest["cost_estimated_usd"] == Decimal("0.125000000")
    assert [newest[c] for c in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_create_tokens")] == [
        111,
        57,
        15,
        8,
    ]
    assert newest["cost_billed_usd"] == Decimal("0.750000000")
    # The rewrite is partitioned by the step's own end, not by when the usage landed.
    assert {str(b.partition) for b in writer.batches if b.schema.name == "steps"} == {"2026-07-13"}


def test_late_usage_committed_while_a_steps_pass_reads_its_window_reaches_the_steps_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A late usage row committed after the window's snapshot opens is not consumed by that pass: the usage the pass
    moves past is all in the facts it rewrites the step from, so the next pass rewrites the step with it."""
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    chunk_id = closed_step(hub, graph, 1)
    egress_sweep(hub, writer).sweep()
    hub.clock.advance(timedelta(hours=3))
    read_candidates = corpus_rows.closing_candidates
    pushed: list[str] = []

    def pushing_after_the_candidates_read(
        conn: sa.Connection, since: datetime, until: datetime, limit: int
    ) -> ClosingCandidates:
        candidates = read_candidates(conn, since, until, limit)
        if not pushed:
            _push_usage(hub, chunk_id, graph_node_id(graph), cost=0.25, late=True)
            pushed.append(chunk_id)
        return candidates

    monkeypatch.setattr(corpus_rows, "closing_candidates", pushing_after_the_candidates_read)
    egress_sweep(hub, writer).sweep()
    egress_sweep(hub, writer).sweep()

    assert pushed == [chunk_id]
    copies = [r for r in egress_rows(writer, "steps") if r["chunk_id"] == chunk_id]
    newest = max(copies, key=lambda c: str(c["exported_at"]))
    assert newest["invocations"] == 2
    assert [newest[c] for c in ("input_tokens", "output_tokens")] == [111, 57]


class _SnapshotDepths:
    """Trace step reads over ``store`` that log, for every candidates and facts read, how many snapshots deep it
    ran, and count the outermost snapshots opened."""

    def __init__(self, store: IReadTraceSteps, depth: int = 0, log: _DepthLog | None = None) -> None:
        self._store = store
        self._depth = depth
        self.log = log or _DepthLog()

    @contextmanager
    def snapshot(self) -> Generator[_SnapshotDepths]:
        if self._depth == 0:
            self.log.outermost += 1
        with self._store.snapshot() as pinned:
            yield _SnapshotDepths(pinned, self._depth + 1, self.log)

    def closing_candidates(self, since: datetime, until: datetime, limit: int) -> ClosingCandidates:
        self.log.reads.append(("candidates", self._depth))
        return self._store.closing_candidates(since, until, limit)

    def step_facts_for(self, chunk_ids: Sequence[str]) -> dict[str, StepFacts]:
        self.log.reads.append(("facts", self._depth))
        return self._store.step_facts_for(chunk_ids)

    def closing_step_facts_for(self, chunk_ids: Sequence[str]) -> dict[str, StepFacts]:
        self.log.reads.append(("facts", self._depth))
        return self._store.closing_step_facts_for(chunk_ids)

    def newest_cursor(self) -> TraceCheckpoint | None:
        return self._store.newest_cursor()

    def newest_export_latch(self) -> HubEventKind | None:
        return self._store.newest_export_latch()


@dataclass
class _DepthLog:
    outermost: int = 0
    reads: list[tuple[str, int]] = field(default_factory=lambda: [])


def test_a_steps_pass_reads_its_window_and_its_late_facts_inside_one_snapshot(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    steps_only = replace(SETTLED, datasets=(STEPS_SCHEMA.name,))
    _anchored(hub, writer, steps_only)
    chunk_id = closed_step(hub, graph, 1)
    egress_sweep(hub, writer, steps_only).sweep()
    hub.clock.advance(timedelta(hours=3))
    _push_usage(hub, chunk_id, graph_node_id(graph), cost=0.25, late=True)
    steps = _SnapshotDepths(trace_store(hub))

    egress_sweep(hub, writer, steps_only, steps=steps).sweep()

    assert steps.log.outermost == 1
    assert steps.log.reads == [("candidates", 2), ("facts", 2), ("facts", 1)]
    assert [r["invocations"] for r in egress_rows(writer, "steps") if r["chunk_id"] == chunk_id][-1] == 2


def test_rows_name_their_runner_as_it_last_registered_and_a_later_copy_follows_a_rename(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    seed_runner(hub, "r1", name="night-runner")
    chunk_id = closed_step(hub, graph, 1)
    egress_sweep(hub, writer).sweep()

    # A rename by restart: same id, new name.
    hub.default_adapter(FleetService).register(added_runner(hub, "r1"), "w1", name="day-runner")
    hub.clock.advance(timedelta(hours=3))
    _push_usage(hub, chunk_id, graph_node_id(graph))
    egress_sweep(hub, writer).sweep()

    named = [("r1", "night-runner"), ("r1", "day-runner")]
    assert [(r["runner_id"], r["runner_name"]) for r in egress_rows(writer, "steps")] == named
    assert [(r["runner_id"], r["runner_name"]) for r in egress_rows(writer, "invocations")] == named


def test_rows_name_their_tenant_as_named_when_written_and_a_later_copy_follows_a_rename(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    tenant, before = default_tenant(hub.engine), _tenant_name(hub)
    chunk_id = closed_step(hub, graph, 1)
    egress_sweep(hub, writer).sweep()

    with hub.engine.begin() as conn:
        conn.execute(sa.update(schema.tenants).where(schema.tenants.c.tenant_id == tenant).values(name="renamed"))
    hub.resolve_hub(OpenTenants).refresh()
    hub.clock.advance(timedelta(hours=3))
    _push_usage(hub, chunk_id, graph_node_id(graph))
    egress_sweep(hub, writer).sweep()

    named = [(tenant, before), (tenant, "renamed")]
    assert [_tenant_of(r) for r in egress_rows(writer, "steps")] == named
    assert [_tenant_of(r) for r in egress_rows(writer, "invocations")] == named


def test_rows_name_their_project_as_known_when_written_and_a_later_copy_follows_a_slug_change(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    project_id, slug, name = home_project(hub)
    chunk_id = closed_step(hub, graph, 1)
    egress_sweep(hub, writer).sweep()

    moved = hub.client.patch(f"/api/projects/{project_id}", json={"slug": "storefront"})
    assert moved.status_code == 200, moved.text
    hub.clock.advance(timedelta(hours=3))
    _push_usage(hub, chunk_id, graph_node_id(graph))
    egress_sweep(hub, writer).sweep()

    named = [(project_id, slug, name), (project_id, "storefront", name)]
    assert [project_of(r) for r in egress_rows(writer, "steps")] == named
    assert [project_of(r) for r in egress_rows(writer, "invocations")] == named


def test_one_sweep_names_each_chunks_own_project_across_two_projects_of_a_tenant(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    home = home_project(hub)
    first = closed_step(hub, graph, 1)
    second = closed_step(hub, graph, 2)
    mobile = seed_project(hub.engine, "mobile")
    with hub.engine.begin() as conn:
        chunks = schema.chunks
        conn.execute(hub_scoped(sa.update(chunks).where(chunks.c.chunk_id == second).values(project_id=mobile)))
    hub.clock.advance(timedelta(seconds=3))

    egress_sweep(hub, writer).sweep()

    expected = {first: home, second: (mobile, "mobile", "mobile")}
    for dataset in ("steps", "invocations"):
        assert {r["chunk_id"]: project_of(r) for r in egress_rows(writer, dataset)} == expected, dataset


def test_the_exports_failure_and_recovery_reach_the_hub_log_and_no_tenants_log(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    sweep = egress_sweep(hub, writer)
    sweep.sweep()
    closed_step(hub, graph, 1)
    seed_open_tenant_chunk(hub, "ten_other", "ch_other", hub.clock.now())
    hub.clock.advance(timedelta(seconds=3))
    writer.fail = _IO
    sweep.sweep()
    writer.fail = None
    hub.clock.advance(timedelta(seconds=61))

    sweep.sweep()

    assert [r["chunk_id"] for r in egress_rows(writer, "steps")][-1] == "ch_other"
    assert kinds(hub) == ["egress-write-failed", "egress-write-recovered"]
    with hub.engine.connect() as conn:
        tenant_kinds = conn.execute(hub_scoped(sa.select(schema.event_log.c.kind))).scalars().all()
    assert [kind for kind in tenant_kinds if kind.startswith("egress-")] == []


def test_usage_for_a_step_that_is_still_open_only_moves_the_position(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    claim(hub, chunk_id, seq=next(_SEQ))
    _push_usage(hub, chunk_id, graph_node_id(graph))

    egress_sweep(hub, writer).sweep()

    assert egress_rows(writer, "steps") == []
    assert len(egress_rows(writer, "invocations")) == 1
    pending = egress_store(hub).newest_cursor("steps")
    assert pending is not None
    assert pending.usage.usage_id == 1
    hub.clock.advance(timedelta(seconds=5))
    pass_build(hub, chunk_id, graph)
    egress_sweep(hub, writer).sweep()
    assert [r["invocations"] for r in egress_rows(writer, "steps")] == [1]


def test_steps_read_usage_even_when_invocations_are_not_exported(tmp_path: Path) -> None:
    config = EgressConfig(directory=Path("unused"), settle_seconds=0, datasets=("steps",))
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer, config)
    chunk_id = closed_step(hub, graph, 1)
    egress_sweep(hub, writer, config).sweep()
    hub.clock.advance(timedelta(minutes=1))
    _push_usage(hub, chunk_id, graph_node_id(graph))

    egress_sweep(hub, writer, config).sweep()

    assert [r["invocations"] for r in egress_rows(writer, "steps")] == [1, 2]
    assert egress_rows(writer, "invocations") == []
    assert egress_store(hub).newest_cursor("invocations") is None


@pytest.mark.parametrize("failure", [_IO, _LOW_DISK])
def test_a_failed_write_holds_the_cursor_backs_off_and_is_announced_once(
    tmp_path: Path, failure: EgressFailure
) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    start = egress_store(hub).newest_cursor("steps")
    closed_step(hub, graph, 1)
    writer.fail = failure

    _sweep_once = egress_sweep(hub, writer)
    _sweep_once.sweep()
    assert egress_store(hub).newest_cursor("steps") == start
    assert kinds(hub) == ["egress-write-failed"]
    [row] = hub_event_rows(hub.engine)
    detail = hub_event_detail(row)
    assert detail["cause"] == failure.cause.value
    assert detail.get("free_bytes") == failure.free_bytes

    # One interval to the first retry, two to the next; a sweep in between writes nothing.
    calls = 0

    class Counting(InMemoryEgressWriter):
        def write(self, batch: EgressBatch) -> FilesWritten | EgressFailure:
            nonlocal calls
            calls += 1
            return super().write(batch)

    counting = Counting()
    counting.fail = failure
    retry = egress_sweep(hub, counting)
    retry.sweep()
    hub.clock.advance(timedelta(seconds=60))
    retry.sweep()
    first = calls
    hub.clock.advance(timedelta(seconds=60))
    retry.sweep()
    assert calls == first  # backing off
    hub.clock.advance(timedelta(seconds=60))
    retry.sweep()
    assert calls == first + 1
    assert kinds(hub) == ["egress-write-failed"]
    assert egress_store(hub).newest_cursor("steps") == start

    counting.fail = None
    hub.clock.advance(timedelta(seconds=240))
    retry.sweep()
    assert len(egress_rows(counting, "steps")) == 1
    assert kinds(hub) == ["egress-write-failed", "egress-write-recovered"]

    closed_step(hub, graph, 10)
    retry.sweep()
    assert len(egress_rows(counting, "steps")) == 2
    assert kinds(hub) == ["egress-write-failed", "egress-write-recovered"]


def test_the_backoff_stops_doubling_at_its_cap(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    closed_step(hub, graph, 1)
    writer.fail = _IO
    sweep = egress_sweep(hub, writer)
    for _ in range(8):
        hub.clock.advance(BACKOFF_CAP)
        sweep.sweep()
    writer.fail = None

    hub.clock.advance(BACKOFF_CAP - timedelta(seconds=1))
    sweep.sweep()
    assert writer.batches == []
    hub.clock.advance(timedelta(seconds=1))
    sweep.sweep()
    assert len(egress_rows(writer, "steps")) == 1


def test_a_restart_during_an_outage_does_not_announce_it_again(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    closed_step(hub, graph, 1)
    writer.fail = _IO
    egress_sweep(hub, writer).sweep()
    assert kinds(hub) == ["egress-write-failed"]

    restarted = egress_sweep(hub, writer)  # a new process: no latch in memory
    hub.clock.advance(timedelta(seconds=60))
    restarted.sweep()
    assert kinds(hub) == ["egress-write-failed"]

    writer.fail = None
    hub.clock.advance(timedelta(seconds=60))
    restarted.sweep()
    assert kinds(hub) == ["egress-write-failed", "egress-write-recovered"]


def test_an_empty_pass_after_a_failure_announces_nothing_until_a_pass_places_files(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    closed_step(hub, graph, 1)
    writer.fail = _IO
    egress_sweep(hub, writer).sweep()
    assert kinds(hub) == ["egress-write-failed"]

    # The held row is still inside a long settle window, so the next due pass writes nothing:
    # an empty pass proves nothing about the directory and must not announce a recovery.
    writer.fail = None
    settling = egress_sweep(hub, writer, EgressConfig(directory=Path("unused"), settle_seconds=600, sweep_seconds=60))
    hub.clock.advance(timedelta(seconds=60))
    settling.sweep()
    assert writer.batches == []
    assert kinds(hub) == ["egress-write-failed"]

    hub.clock.advance(timedelta(seconds=600))
    settling.sweep()
    assert len(egress_rows(writer, "steps")) == 1
    assert kinds(hub) == ["egress-write-failed", "egress-write-recovered"]


def test_a_failure_in_the_second_dataset_keeps_the_first_datasets_cursor_advanced(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)

    class FailsInvocations(InMemoryEgressWriter):
        def write(self, batch: EgressBatch) -> FilesWritten | EgressFailure:
            return _IO if batch.schema.name == "invocations" else super().write(batch)

    writer = FailsInvocations()
    _anchored(hub, writer)
    closed_step(hub, graph, 1)

    egress_sweep(hub, writer).sweep()

    steps = egress_store(hub).newest_cursor("steps")
    invocations = egress_store(hub).newest_cursor("invocations")
    assert steps is not None
    assert steps.row_count == 1
    assert invocations is not None
    assert invocations.row_count == 0
    assert kinds(hub) == ["egress-write-failed"]


def test_a_write_that_raises_is_a_failure_like_any_other(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)

    class Raises(InMemoryEgressWriter):
        def write(self, batch: EgressBatch) -> FilesWritten | EgressFailure:
            raise OSError("disk detached")

    writer = Raises()
    _anchored(hub, writer)
    closed_step(hub, graph, 1)
    egress_sweep(hub, writer).sweep()
    assert kinds(hub) == ["egress-write-failed"]


def test_turning_the_export_off_and_on_resumes_from_the_cursor(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    closed_step(hub, graph, 1)
    egress_sweep(hub, writer).sweep()
    hub.clock.advance(timedelta(days=2))
    closed_while_off = closed_step(hub, graph, 2)
    hub.clock.advance(timedelta(days=2))

    resumed = InMemoryEgressWriter()
    egress_sweep(hub, resumed).sweep()

    assert [r["chunk_id"] for r in egress_rows(resumed, "steps")] == [closed_while_off]
    assert kinds(hub) == []


@pytest.mark.parametrize("dataset", ["steps", "invocations", "events"])
def test_reset_between_absent_read_and_anchor_survives_and_next_sweep_replays(tmp_path: Path, dataset: str) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    start = hub.clock.now() - timedelta(hours=1)
    closed_step(hub, graph, 1, usage=1)
    if dataset == "events":
        seed_open_tenant_chunk(hub, "ten_other", "ch_other", hub.clock.now())
        hub.clock.advance(timedelta(seconds=3))
    config = EgressConfig(directory=tmp_path, settle_seconds=0, datasets=(dataset,))

    class ResetBeforeAnchor(EgressStore):
        def append_cursor(self, record: EgressCheckpoint, *, after: int | None) -> bool:
            assert after is None
            self.reset_cursor(plan_reset(dataset, start, now=hub.clock.now()))
            return super().append_cursor(record, after=after)

    racing = ResetBeforeAnchor(
        hub_store_connections(hub.engine),
        hub_events=hub_events_of(hub.engine),
        usage=build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus,
    )
    egress_sweep(hub, writer, config, store=racing).sweep()
    current = egress_store(hub).newest_cursor(dataset)
    assert current is not None and current.position == start
    egress_sweep(hub, writer, config).sweep()
    assert egress_rows(writer, dataset)
    assert kinds(hub) == []


@pytest.mark.parametrize("dataset", ["steps", "invocations", "events"])
def test_reset_after_manifest_keeps_reset_and_replays_to_immutable_files(tmp_path: Path, dataset: str) -> None:
    directory = tmp_path / "out"
    directory.mkdir()
    config = EgressConfig(directory=directory, settle_seconds=0, min_free_bytes=0, datasets=(dataset,))
    hub, graph = egress_hub(tmp_path)
    store = egress_store(hub)
    settings = EgressWriterSettings(max_rows_per_file=100, min_free_bytes=0)
    start = hub.clock.now() - timedelta(hours=1)
    _anchored(hub, NdjsonEgressWriter(directory, settings, "anchor"), config)
    closed_step(hub, graph, 1)
    if dataset == "events":
        seed_open_tenant_chunk(hub, "ten_other", "ch_other", hub.clock.now())
        hub.clock.advance(timedelta(seconds=3))

    class ResetAfterCommit(NdjsonEgressWriter):
        def commit_pass(
            self, egress_pass: EgressPass, placed: Sequence[PlacedFile]
        ) -> ManifestCommitted | EgressFailure:
            result = super().commit_pass(egress_pass, placed)
            store.reset_cursor(plan_reset(dataset, start, now=hub.clock.now()))
            return result

    egress_sweep(hub, ResetAfterCommit(directory, settings, "aaaaaa"), config).sweep()
    current = store.newest_cursor(dataset)
    assert current is not None and current.position == start
    original = {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
    assert list((directory / "_manifests").glob("*.json"))
    egress_sweep(hub, NdjsonEgressWriter(directory, settings, "bbbbbb"), config).sweep()
    assert all((directory / path).read_bytes() == contents for path, contents in original.items())
    manifests = list((directory / "_manifests").glob("*.json"))
    assert len(manifests) == 2
    for manifest in manifests:
        for entry in json.loads(manifest.read_text())["files"]:
            assert len(_lines(directory / entry["path"])) == entry["rows"] > 0
    assert kinds(hub) == []


@pytest.mark.parametrize("dataset", ["steps", "invocations", "events"])
def test_reset_before_empty_advance_wins(tmp_path: Path, dataset: str) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    config = EgressConfig(directory=tmp_path, settle_seconds=0, datasets=(dataset,))
    _anchored(hub, writer, config)
    start = hub.clock.now() - timedelta(hours=1)
    if dataset == "steps":
        chunk = ingest(hub, [{"source": "default", "ref": "1"}])
        claim(hub, chunk, seq=next(_SEQ))
        _push_usage(hub, chunk, graph_node_id(graph))
    elif dataset == "invocations":
        closed_step(hub, graph, 1)
    else:
        seed_open_tenant_chunk(hub, "ten_other", "ch_other", hub.clock.now())
        hub.clock.advance(timedelta(seconds=3))

    class MissingFacts(_SnapshotDepths):
        def step_facts_for(self, chunk_ids: Sequence[str]) -> dict[str, StepFacts]:
            return {}

        def closing_step_facts_for(self, chunk_ids: Sequence[str]) -> dict[str, StepFacts]:
            return {}

    class ResetBeforeAdvance(EgressStore):
        def append_cursor(self, record: EgressCheckpoint, *, after: int | None) -> bool:
            assert after is not None and record.row_count == 0
            self.reset_cursor(plan_reset(dataset, start, now=hub.clock.now()))
            return super().append_cursor(record, after=after)

    racing = ResetBeforeAdvance(
        hub_store_connections(hub.engine),
        hub_events=hub_events_of(hub.engine),
        usage=build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus,
    )
    egress_sweep(hub, writer, config, store=racing, steps=MissingFacts(trace_store(hub))).sweep()
    current = egress_store(hub).newest_cursor(dataset)
    assert current is not None and current.position == start
    assert writer.batches == []
    assert kinds(hub) == []


def test_a_crash_before_the_cursor_writes_the_same_rows_again_in_new_files(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    directory = tmp_path / "out"
    directory.mkdir()
    settings = EgressWriterSettings(max_rows_per_file=100, min_free_bytes=0)
    store = egress_store(hub)
    first = NdjsonEgressWriter(directory, settings, "aaaaaa")
    _anchored(hub, first)
    chunk_id = closed_step(hub, graph, 1)

    class Killed(Exception):
        pass

    class DiesBeforeCursor(EgressStore):
        def append_cursor(self, record: EgressCheckpoint, *, after: int | None) -> bool:
            raise Killed

    with pytest.raises(Killed):
        egress_sweep(
            hub,
            first,
            store=DiesBeforeCursor(
                hub_store_connections(hub.engine),
                hub_events=hub_events_of(hub.engine),
                usage=build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus,
            ),
        ).sweep()
    placed_before = sorted(p.name for p in directory.rglob("*.ndjson.gz"))
    assert placed_before
    hub.clock.advance(timedelta(seconds=10))

    second = NdjsonEgressWriter(directory, settings, "bbbbbb")
    egress_sweep(hub, second, store=store).sweep()

    def rows(prefix: str) -> list[dict[str, object]]:
        out: list[dict[str, object]] = []
        for path in sorted(directory.glob(f"{prefix}/v1/*/*.ndjson.gz")):
            out += [json.loads(line) for line in _lines(path)]
        return out

    copies = [r for r in rows("steps") if r["chunk_id"] == chunk_id]
    assert len(copies) == 2
    assert {k: v for k, v in copies[0].items() if k != "exported_at"} == {
        k: v for k, v in copies[1].items() if k != "exported_at"
    }
    step_files = sorted(p.name for p in directory.glob("steps/v1/*/*.ndjson.gz"))
    assert len(step_files) == 2 == len(set(step_files))
    assert placed_before == [step_files[0]]  # the first pass's file is untouched; the rewrite is a new name


def test_a_real_directory_holds_files_and_manifests_that_agree(tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    config = EgressConfig(directory=tmp_path / "out", settle_seconds=0, min_free_bytes=0)
    hub, graph = egress_hub(tmp_path, config)
    sweep = egress_sweep_of(hub)
    assert sweep is not None
    sweep.sweep()
    closed_step(hub, graph, 1, usage=2)

    sweep.sweep()

    directory = tmp_path / "out"
    manifests = sorted((directory / "_manifests").glob("*.json"))
    assert len(manifests) == 2
    for manifest in manifests:
        document = json.loads(manifest.read_text())
        for entry in document["files"]:
            assert len(_lines(directory / entry["path"])) == entry["rows"]
    assert (directory / "_schema" / "steps.v1.json").exists()
    assert (directory / "_schema" / "invocations.v1.json").exists()
    names = {f["dataset"] for m in manifests for f in json.loads(m.read_text())["files"]}
    assert names == {"steps", "invocations"}


def test_a_missing_directory_fails_the_first_write_not_startup(tmp_path: Path) -> None:
    config = EgressConfig(directory=tmp_path / "never-made", settle_seconds=0, min_free_bytes=0)
    hub, graph = egress_hub(tmp_path, config)
    sweep = egress_sweep_of(hub)
    assert sweep is not None
    sweep.sweep()
    closed_step(hub, graph, 1)

    sweep.sweep()

    assert kinds(hub) == ["egress-write-failed"]


def test_parquet_without_its_extra_keeps_the_hub_serving_and_records_one_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def without_pyarrow(format: Literal["ndjson", "parquet"]) -> EgressUnavailable:
        return EgressUnavailable("parquet needs pyarrow")

    monkeypatch.setattr("winter_fleet.hub.egress.factory.writer_unavailable", without_pyarrow)
    config = EgressConfig(directory=tmp_path / "out", format="parquet")
    hub, _graph = egress_hub(tmp_path, config)

    assert egress_sweep_of(hub) is None
    assert [s for s in Sweep.all(_app(hub)) if "egress" in s.logger_name] == []
    hub_app.announce_rejected_egress(
        config, hub.resolve_hub(EgressBoot), hub.resolve_hub(HubEventLogService), hub.clock
    )
    assert kinds(hub) == ["egress-config-rejected"]
    assert hub.client.get("/api/health").status_code == 200


@pytest.mark.parametrize(
    ("schema_", "row"),
    [(STEPS_SCHEMA, ExportedStep), (INVOCATIONS_SCHEMA, ExportedInvocation)],
    ids=["steps", "invocations"],
)
def test_each_dataset_schema_names_exactly_its_row_fields_in_order(
    schema_: DatasetSchema, row: type[ExportedStep] | type[ExportedInvocation]
) -> None:
    assert [c.name for c in schema_.columns] == [f.name for f in fields(row)]
    assert all(c.meaning for c in schema_.columns)


def test_the_store_returns_usage_in_position_order_past_a_position_and_bounded_by_the_limit(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    store = egress_store(hub)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    claim(hub, chunk_id, seq=next(_SEQ))
    for _ in range(4):
        _push_usage(hub, chunk_id, graph_node_id(graph))
        hub.clock.advance(timedelta(seconds=1))
    start = UsagePosition(hub.clock.now() - timedelta(days=1))

    assert [r.usage_id for r in store.usage_after(start, hub.clock.now(), 10)] == [1, 2, 3, 4]
    assert [r.usage_id for r in store.usage_after(start, hub.clock.now(), 2)] == [1, 2]
    second = store.usage_after(start, hub.clock.now(), 2)[1]
    after = UsagePosition(second.fact.recorded_at, second.usage_id)
    assert [r.usage_id for r in store.usage_after(after, hub.clock.now(), 10)] == [3, 4]
    until = store.usage_after(start, hub.clock.now(), 10)[2].fact.recorded_at
    assert [r.usage_id for r in store.usage_after(after, until, 10)] == [3]
    assert store.usage_after(UsagePosition(hub.clock.now()), hub.clock.now(), 10) == []


def test_the_store_answers_each_datasets_own_newest_cursor(tmp_path: Path) -> None:
    hub, _graph = egress_hub(tmp_path)
    store = egress_store(hub)
    assert store.newest_cursor("steps") is None
    writer = InMemoryEgressWriter()
    _anchored(hub, writer)
    hub.clock.advance(timedelta(seconds=30))
    egress_sweep(hub, writer).sweep()
    steps, invocations = store.newest_cursor("steps"), store.newest_cursor("invocations")
    assert steps is not None
    assert invocations is not None
    assert steps.step is not None
    assert invocations.step is None
    assert store.newest_egress_latch() is None


def test_an_idle_pass_reads_no_closing_candidates_however_many_steps_are_open(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    sweep = egress_sweep(hub, writer)
    sweep.sweep()
    closed_step(hub, graph, 1)
    measured: list[tuple[int, int]] = []
    for batch in range(3):
        for ref in range(3):
            chunk_id = ingest(hub, [{"source": "default", "ref": str(100 + batch * 3 + ref)}])
            claim(hub, chunk_id, seq=next(_SEQ))
            _push_usage(hub, chunk_id, graph_node_id(graph))
        hub.clock.advance(timedelta(seconds=1))
        sweep.sweep()  # reads the new rows once and moves past them
        cursor_rows = egress_cursor_rows(hub)
        measured.append((count_queries(hub.engine, sweep.sweep), count_rows_read(hub.engine, sweep.sweep)))
        assert egress_cursor_rows(hub) == cursor_rows

    assert len(set(measured)) == 1
    assert len(egress_rows(writer, "steps")) == 1


def test_a_step_open_while_the_cursor_passed_is_written_once_when_it_closes(tmp_path: Path) -> None:
    hub, graph = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    sweep = egress_sweep(hub, writer)
    sweep.sweep()
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    claim(hub, chunk_id, seq=next(_SEQ))
    _push_usage(hub, chunk_id, graph_node_id(graph))
    for _ in range(3):
        hub.clock.advance(timedelta(seconds=1))
        sweep.sweep()
    assert egress_rows(writer, "steps") == []

    pass_build(hub, chunk_id, graph)
    for _ in range(3):
        hub.clock.advance(timedelta(seconds=1))
        sweep.sweep()

    assert [r["chunk_id"] for r in egress_rows(writer, "steps")] == [chunk_id]
    assert len(egress_rows(writer, "invocations")) == 1


def test_live_settings_apply_on_next_sweep_without_reanchoring(tmp_path: Path) -> None:

    from tests.support.hub_event_rows import hub_event_log_of
    from winter_fleet.hub.domain.observability.egress.sweep import EgressSweep

    hub, _ = egress_hub(tmp_path)
    writer = InMemoryEgressWriter()
    config = replace(SETTLED, datasets=(STEPS_SCHEMA.name,))
    corpus = build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus
    sweep = EgressSweep(
        steps=trace_store(hub),
        egress=egress_store(hub),
        event_reads=corpus,
        paths=None,
        writer=writer,
        events=hub_event_log_of(hub.engine),
        clock=hub.clock,
        config=lambda: config,
    )
    sweep.sweep()
    first = egress_store(hub).newest_cursor(STEPS_SCHEMA.name)
    config = replace(config, datasets=(STEPS_SCHEMA.name, INVOCATIONS_SCHEMA.name))
    sweep.sweep()
    assert egress_store(hub).newest_cursor(STEPS_SCHEMA.name) == first
    assert egress_store(hub).newest_cursor(INVOCATIONS_SCHEMA.name) is not None


def test_a_live_edit_that_drops_events_for_want_of_a_key_records_one_rejection(tmp_path: Path) -> None:
    from tests.support.hub_event_rows import hub_event_log_of
    from winter_fleet.hub.domain.observability.egress.boot import EgressPathKey
    from winter_fleet.hub.domain.observability.egress.sweep import EgressSweep

    hub, _ = egress_hub(tmp_path)
    boot = EgressBoot(replace(SETTLED, file_paths="hashed", datasets=(STEPS_SCHEMA.name,)), EgressPathKey())
    live = boot.config
    exported = lambda: export_paths(live, None)  # noqa: E731
    corpus = build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus
    sweep = EgressSweep(
        steps=trace_store(hub),
        egress=egress_store(hub),
        event_reads=corpus,
        paths=None,
        writer=InMemoryEgressWriter(),
        events=hub_event_log_of(hub.engine),
        clock=hub.clock,
        config=lambda: exported().config,
        missing_key=lambda: exported().missing_key_env,
        announced_missing_key=boot.missing_path_key(),
    )
    sweep.sweep()
    assert kinds(hub) == []

    live = replace(live, datasets=(STEPS_SCHEMA.name, EVENTS_SCHEMA.name))
    for _ in range(2):
        hub.clock.advance(timedelta(seconds=1))
        sweep.sweep()

    assert kinds(hub) == ["egress-config-rejected"]
    [row] = hub_event_rows(hub.engine)
    assert hub_event_detail(row) == {"setting": "egress.path_key_env", "value": live.path_key_env}


def test_writer_rebuilt_only_for_file_and_space_settings() -> None:
    from winter_fleet.hub.egress.factory import ConfiguredWriter

    original = InMemoryEgressWriter()
    built: list[EgressWriterSettings] = []

    def build(settings: EgressWriterSettings) -> IEgressWriter:
        built.append(settings)
        return InMemoryEgressWriter()

    settings = EgressWriterSettings(SETTLED.max_rows_per_file, SETTLED.min_free_bytes)
    cached = ConfiguredWriter(original, settings, build)
    assert cached.for_config(replace(SETTLED, batch_limit=1)) is original
    replacement = cached.for_config(replace(SETTLED, min_free_bytes=2))
    assert replacement is not original
    assert cached.for_config(replace(SETTLED, min_free_bytes=2, batch_limit=3)) is replacement
    assert built == [EgressWriterSettings(SETTLED.max_rows_per_file, 2)]
