"""The trace export sweep (component tier) — closed steps driven through the hub's real routes,
told to the in-memory exporter one ``sweep()`` at a time against a fixed clock."""

from __future__ import annotations

import itertools
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.config_inputs import build_hosted_hub_app, init_hub
from tests.support.hub_event_rows import hub_event_detail, hub_event_kinds, hub_event_rows
from tests.support.scaffolding import (
    HubHarness,
    InMemoryTraceExporter,
    count_queries,
    count_rows_read,
    hub_scoped,
    ingest,
    trace_sweep_of,
)
from tests.support.trace_export_world import closed_pair, trace_export_sweep
from tests.support.trace_hub import claim, pass_build, trace_hub, trace_store
from winter_fleet.foundation.lane_retry import BACKOFF_CAP
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.foundation.trace_ids import (
    SpanRole,
    StepKey,
    chunk_span_id,
    lifetime_context,
    lifetime_trace_id,
    span_id,
)
from winter_fleet.hub import app as hub_app
from winter_fleet.hub.app import Sweep
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.observability.tracing.cursor import CursorKey
from winter_fleet.hub.domain.observability.tracing.repository import TraceCheckpoint
from winter_fleet.hub.domain.observability.tracing.sweep import TraceExportSweep
from winter_fleet.hub.domain.sweeps.names import SweepName
from winter_fleet.hub.store import schema

_SETTLED = TracingConfig(settle_seconds=0, sweep_seconds=60, max_lag_seconds=3600)


def _row_count(hub: HubHarness) -> int:
    with hub.engine.connect() as conn:
        return conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(schema.trace_cursor))).scalar_one()


def _kinds(hub: HubHarness) -> list[str]:
    return hub_event_kinds(hub.engine, "trace-")


def _skipped_detail(hub: HubHarness) -> dict[str, Any]:
    [row] = hub_event_rows(hub.engine, "trace-window-skipped")
    return hub_event_detail(row)


def _hub(tmp_path: Path, config: TracingConfig = _SETTLED) -> tuple[HubHarness, InMemoryTraceExporter]:
    exporter = InMemoryTraceExporter()
    hub, _graph = trace_hub(tmp_path, trace_exporter=exporter, tracing=config)
    return hub, exporter


def _roots(exporter: InMemoryTraceExporter) -> list[int]:
    """The step roots told so far — the work root and the lifetime root are the traces' own, so a step root is found by name."""
    return [s.context.span_id for s in exporter.spans if s.name.startswith(("step ", "gate "))]


def _chunk_spans(exporter: InMemoryTraceExporter, name: str) -> list[int]:
    return [s.context.span_id for s in exporter.spans if s.name == name]


def _root(chunk_id: str) -> int:
    return span_id(StepKey.attempt(chunk_id, 1), SpanRole.STEP)


def test_the_first_pass_starts_the_cursor_at_now_and_exports_nothing(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path)
    closed_pair(hub)  # closed before tracing was on: history is told only by replay
    hub.clock.advance(timedelta(seconds=1))

    trace_export_sweep(hub).sweep()

    assert trace_store(hub).newest_cursor() == TraceCheckpoint(CursorKey.opening(hub.clock.now()), 0, hub.clock.now())
    assert exporter.attempts == 0
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == 0
    assert _row_count(hub) == 1


def test_a_failed_first_cursor_write_retries_start_without_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, exporter = _hub(tmp_path)
    sweep = trace_export_sweep(hub)
    append = sweep.steps.append_cursor
    attempts = 0

    def append_once_failed(record: TraceCheckpoint) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("transient cursor write failure")
        append(record)

    monkeypatch.setattr(sweep.steps, "append_cursor", append_once_failed)
    with pytest.raises(OSError, match="transient cursor write failure"):
        sweep.sweep()
    assert trace_store(hub).newest_cursor() is None

    sweep.sweep()
    assert attempts == 2
    assert trace_store(hub).newest_cursor() == TraceCheckpoint(CursorKey.opening(hub.clock.now()), 0, hub.clock.now())
    closed_pair(hub)
    sweep.sweep()
    assert len(_roots(exporter)) == 2


def test_closed_steps_are_told_in_total_order_and_the_cursor_moves_after_acceptance(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path, TracingConfig(settle_seconds=0, batch_limit=1))
    trace_export_sweep(hub).sweep()
    moved, stopped = closed_pair(hub)
    tie = hub.clock.now()
    keys = sorted([CursorKey(tie, moved, 1), CursorKey(tie, stopped, 1), CursorKey.chunk_finished(tie, stopped)])

    for _ in range(8):
        trace_export_sweep(hub).sweep()

    # One item a batch, in cursor order, each batch's cursor row written after it was accepted.
    assert [len({s.context.trace_id for s in batch}) for batch in exporter.batches] == [
        2 if k.epoch == -1 else 1 for k in keys
    ]
    assert _roots(exporter) == [_root(k.chunk_id) for k in keys if k.epoch == 1]
    assert len(_chunk_spans(exporter, "chunk")) == len(_chunk_spans(exporter, "chunk work")) == 1
    newest = trace_store(hub).newest_cursor()
    assert newest is not None
    assert newest.position == CursorKey.past(tie)
    assert newest.span_count == len(exporter.batches[2])


def test_each_chunk_is_told_in_both_traces_exactly_once_however_often_the_sweep_runs(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()
    _moved, stopped = closed_pair(hub)

    for _ in range(5):
        trace_export_sweep(hub).sweep()
        hub.clock.advance(timedelta(seconds=61))

    assert _chunk_spans(exporter, "chunk work") == [chunk_span_id(stopped)]
    assert _chunk_spans(exporter, "chunk") == [lifetime_context(stopped).span_id]
    assert {s.service_name for s in exporter.spans if s.context.trace_id == lifetime_trace_id(stopped)} == {
        "blizzard-chunk"
    }
    assert len(_roots(exporter)) == 2
    assert {s.parent_span_id for s in exporter.spans if s.name.startswith("step ")} == {
        chunk_span_id(stopped),
        chunk_span_id(_moved),
    }


def test_a_step_inside_the_settle_window_waits(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path, TracingConfig(settle_seconds=300))
    trace_export_sweep(hub).sweep()
    closed_pair(hub)

    hub.clock.advance(timedelta(seconds=299))
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == 0

    hub.clock.advance(timedelta(seconds=1))
    trace_export_sweep(hub).sweep()
    assert len(_roots(exporter)) == 2


@pytest.mark.parametrize("mode", ["refuses", "raises"])
def test_a_failed_export_holds_the_cursor_backs_off_and_is_announced_once(tmp_path: Path, mode: str) -> None:
    hub, exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()
    start = trace_store(hub).newest_cursor()
    closed_pair(hub)
    exporter.fail = mode == "refuses"
    exporter.raises = mode == "raises"

    trace_export_sweep(hub).sweep()
    assert exporter.attempts == 1
    assert trace_store(hub).newest_cursor() == start
    assert _kinds(hub) == ["trace-export-failed"]

    # The first retry waits one interval, the next two: a sweep in between does not call the exporter.
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == 1
    hub.clock.advance(timedelta(seconds=60))
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == 2
    hub.clock.advance(timedelta(seconds=60))
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == 2
    hub.clock.advance(timedelta(seconds=60))
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == 3
    assert _kinds(hub) == ["trace-export-failed"]
    assert trace_store(hub).newest_cursor() == start

    exporter.fail = exporter.raises = False
    hub.clock.advance(timedelta(seconds=240))
    trace_export_sweep(hub).sweep()
    assert len(_roots(exporter)) == 2
    assert _kinds(hub) == ["trace-export-failed", "trace-export-recovered"]

    closed_pair(hub, ref=10)
    trace_export_sweep(hub).sweep()
    assert len(_roots(exporter)) == 4
    assert _kinds(hub) == ["trace-export-failed", "trace-export-recovered"]


def test_the_backoff_stops_doubling_at_its_cap(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path, TracingConfig(settle_seconds=0, max_lag_seconds=86400))
    trace_export_sweep(hub).sweep()
    closed_pair(hub)
    exporter.fail = True
    for _ in range(8):
        hub.clock.advance(BACKOFF_CAP)
        trace_export_sweep(hub).sweep()
    attempts = exporter.attempts

    hub.clock.advance(BACKOFF_CAP - timedelta(seconds=1))
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == attempts
    hub.clock.advance(timedelta(seconds=1))
    trace_export_sweep(hub).sweep()
    assert exporter.attempts == attempts + 1


def test_a_restart_during_an_outage_does_not_announce_it_again(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()
    closed_pair(hub)
    exporter.fail = True
    trace_export_sweep(hub).sweep()
    assert _kinds(hub) == ["trace-export-failed"]

    restarted, again = _hub(tmp_path)
    restarted.clock.instant = hub.clock.now()
    again.fail = True
    trace_export_sweep(restarted).sweep()
    assert again.attempts == 1
    assert _kinds(restarted) == ["trace-export-failed"]

    again.fail = False
    restarted.clock.advance(timedelta(seconds=60))
    trace_export_sweep(restarted).sweep()
    assert len(_roots(again)) == 2
    assert _kinds(restarted) == ["trace-export-failed", "trace-export-recovered"]


def test_an_unsent_step_older_than_the_lag_cap_jumps_the_cursor_and_records_the_window(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()
    start = trace_store(hub).newest_cursor()
    assert start is not None
    closed_pair(hub)
    exporter.fail = True
    trace_export_sweep(hub).sweep()

    hub.clock.advance(timedelta(seconds=3600 + 60))
    exporter.fail = False
    trace_export_sweep(hub).sweep()

    boundary = hub.clock.now() - timedelta(seconds=3600)
    newest = trace_store(hub).newest_cursor()
    assert newest == TraceCheckpoint(CursorKey.opening(boundary), 0, hub.clock.now())
    assert exporter.batches == []
    assert _kinds(hub) == ["trace-export-failed", "trace-window-skipped"]
    detail = _skipped_detail(hub)
    assert detail["reason"] == "lag-cap"
    assert detail["since"]["at"] == start.position.at.isoformat()
    assert detail["until"] == boundary.isoformat()


def test_a_cursor_stale_only_because_the_fleet_was_idle_never_jumps(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()

    hub.clock.advance(timedelta(days=3))
    trace_export_sweep(hub).sweep()

    assert _row_count(hub) == 1
    assert _kinds(hub) == []
    closed_pair(hub)
    trace_export_sweep(hub).sweep()
    assert len(_roots(exporter)) == 2


def test_re_enabling_after_a_long_gap_jumps_to_now_and_records_what_it_skipped(tmp_path: Path) -> None:
    hub, _exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()
    start = trace_store(hub).newest_cursor()
    assert start is not None
    closed_pair(hub)  # closed while tracing was off again

    restarted, exporter = _hub(tmp_path)
    restarted.clock.instant = hub.clock.now()
    restarted.clock.advance(timedelta(seconds=3600 + 60))
    trace_export_sweep(restarted).sweep()

    assert trace_store(restarted).newest_cursor() == TraceCheckpoint(
        CursorKey.opening(restarted.clock.now()), 0, restarted.clock.now()
    )
    assert exporter.attempts == 0
    detail = _skipped_detail(restarted)
    assert detail["reason"] == "enable-after-gap"
    assert detail["since"]["at"] == start.position.at.isoformat()
    assert detail["until"] == restarted.clock.now().isoformat()


def _skipped_count(hub: HubHarness) -> int:
    return _kinds(hub).count("trace-window-skipped")


def _gapped_restart(tmp_path: Path) -> HubHarness:
    hub, _exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()
    closed_pair(hub)
    restarted, _again = _hub(tmp_path)
    restarted.clock.instant = hub.clock.now()
    restarted.clock.advance(timedelta(seconds=3600 + 60))
    return restarted


def test_a_failed_jump_write_retries_and_records_the_skipped_window_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restarted = _gapped_restart(tmp_path)
    sweep = trace_export_sweep(restarted)
    append = sweep.steps.append_cursor
    attempts = 0

    def append_once_failed(record: TraceCheckpoint) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("transient cursor write failure")
        append(record)

    monkeypatch.setattr(sweep.steps, "append_cursor", append_once_failed)
    with pytest.raises(OSError, match="transient cursor write failure"):
        sweep.sweep()
    assert _skipped_count(restarted) == 0

    sweep.sweep()
    sweep.sweep()
    assert _skipped_count(restarted) == 1


def test_a_jump_whose_cursor_write_never_succeeds_records_no_skipped_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restarted = _gapped_restart(tmp_path)
    sweep = trace_export_sweep(restarted)

    def append_always_failed(record: TraceCheckpoint) -> None:
        raise OSError("cursor store down")

    monkeypatch.setattr(sweep.steps, "append_cursor", append_always_failed)
    for _ in range(3):
        with pytest.raises(OSError, match="cursor store down"):
            sweep.sweep()
    assert _skipped_count(restarted) == 0


def test_a_gap_that_closed_nothing_jumps_without_an_event(tmp_path: Path) -> None:
    hub, _exporter = _hub(tmp_path)
    trace_export_sweep(hub).sweep()

    restarted, _again = _hub(tmp_path)
    restarted.clock.instant = hub.clock.now()
    restarted.clock.advance(timedelta(seconds=3600 + 60))
    trace_export_sweep(restarted).sweep()

    assert _row_count(restarted) == 2
    assert _kinds(restarted) == []


def test_a_hub_with_tracing_off_has_no_trace_sweep_and_writes_no_cursor(tmp_path: Path) -> None:
    hub, _graph = trace_hub(tmp_path)
    closed_pair(hub)
    assert trace_sweep_of(hub) is None
    assert hub.app is not None
    hub.app.state.shutdown = None

    sweeps = list(Sweep.all(hub.app))
    assert "winter_fleet.hub.trace_export" not in [s.logger_name for s in sweeps]
    for sweep in sweeps:
        sweep.reconciler()

    assert _row_count(hub) == 0


def test_a_hub_with_tracing_on_yields_the_trace_sweep(tmp_path: Path) -> None:
    hub, _exporter = _hub(tmp_path)
    assert hub.app is not None
    hub.app.state.shutdown = None

    traced = [s for s in Sweep.all(hub.app) if s.logger_name == "winter_fleet.hub.trace_export"]

    assert [s.config_name for s in traced] == [SweepName.TRACE_EXPORT]
    assert traced[0].interval_seconds == _SETTLED.sweep_seconds


_OTEL_ENABLEMENT = (
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_TRACES_EXPORTER",
    "OTEL_SDK_DISABLED",
    "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL",
    "OTEL_EXPORTER_OTLP_PROTOCOL",
)


def _refuse_construction(*args: object, **kwargs: object) -> None:
    raise AssertionError("no trace exporter may be built while tracing is off")


def test_the_hosted_app_builds_no_exporter_without_an_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _OTEL_ENABLEMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(hub_app, "otlp_trace_exporter", _refuse_construction)

    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))

    assert app.state.hub_process.resolver.get(TraceExportSweep | None) is None


def test_the_hosted_app_wires_the_sweep_when_an_endpoint_enables_tracing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in _OTEL_ENABLEMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    built: list[InMemoryTraceExporter] = []

    def construct(*args: object, **kwargs: object) -> InMemoryTraceExporter:
        built.append(InMemoryTraceExporter())
        return built[-1]

    monkeypatch.setattr(hub_app, "otlp_trace_exporter", construct)

    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))

    assert len(built) == 1
    assert app.state.hub_process.resolver.get(TraceExportSweep | None) is not None


def _open_steps(hub: HubHarness, count: int, seqs: itertools.count[int]) -> None:
    """``count`` chunks claimed and left running — each an open step with nothing closing."""
    for _ in range(count):
        chunk_id = ingest(hub, [{"source": "default", "ref": str(next(seqs))}])
        claim(hub, chunk_id, seq=next(seqs))


def test_an_idle_pass_reads_no_closing_candidates_however_many_steps_are_open(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path)
    sweep = trace_export_sweep(hub)
    sweep.sweep()
    closed_pair(hub)
    seqs = itertools.count(100)
    measured: list[tuple[int, int]] = []
    for _ in range(3):
        hub.clock.advance(timedelta(seconds=1))
        sweep.sweep()  # reads the new rows once and moves past them
        rows_before = _row_count(hub)
        measured.append((count_queries(hub.engine, sweep.sweep), count_rows_read(hub.engine, sweep.sweep)))
        assert _row_count(hub) == rows_before
        _open_steps(hub, 3, seqs)

    assert len(set(measured)) == 1
    assert len(_roots(exporter)) == 2


def test_an_open_step_that_closes_later_is_told_once_after_the_cursor_passed_its_opening(tmp_path: Path) -> None:
    hub, exporter = _hub(tmp_path)
    sweep = trace_export_sweep(hub)
    sweep.sweep()
    graph = hub.default_adapter(IReadGraphRepository).get_enabled_by_name("default-delivery")
    assert graph is not None
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    claim(hub, chunk_id, seq=1)
    for _ in range(3):
        hub.clock.advance(timedelta(seconds=1))
        sweep.sweep()
    assert _roots(exporter) == []

    hub.clock.advance(timedelta(seconds=1))
    pass_build(hub, chunk_id, graph)
    for _ in range(3):
        sweep.sweep()
        hub.clock.advance(timedelta(seconds=1))

    assert _roots(exporter) == [_root(chunk_id)]


def test_replay_reads_window_limit_at_each_request(tmp_path: Path) -> None:
    from dataclasses import replace

    from winter_fleet.hub.domain.observability.tracing.replay import ReplayWindowRefused, TraceReplay

    hub, exporter = _hub(tmp_path)
    config = _SETTLED
    replay = TraceReplay(steps=trace_store(hub), exporter=exporter, clock=hub.clock, config=lambda: config)
    until = hub.clock.now()
    since = until - timedelta(seconds=10)
    replay.replay(since, until, dry_run=True)
    config = replace(config, replay_max_window=5)
    with pytest.raises(ReplayWindowRefused):
        replay.replay(since, until, dry_run=True)
