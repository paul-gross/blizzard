"""The trace export sweep: tells closed node steps and finished chunks, in cursor order, to the configured exporter.

Contract: ``blizzard-product:/delivered/tracing/fleet-spans/spec/emission.md`` §What a sweep does,
§The cursor and §Delivery semantics. Every collaborator is injected, so :meth:`TraceExportSweep.sweep`
is one complete, directly-callable pass (``bzh:steppable-loop``)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.lane_retry import OutageLatch
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.foundation.trace_export.cursor import CursorJump, first_pass_jump, lag_cap_jump
from winter_fleet.foundation.trace_export.exporter import ITraceExporter
from winter_fleet.foundation.trace_spans import FinishedSpan
from winter_fleet.hub.domain.observability.hub_events import HubEventKind, HubEventLogService
from winter_fleet.hub.domain.observability.tracing.cursor import CursorKey
from winter_fleet.hub.domain.observability.tracing.repository import IWriteTraceCursor, TraceCheckpoint
from winter_fleet.hub.domain.observability.tracing.window import assemble_window, oldest_unsent, read_window

_log = get_logger("winter_fleet.hub.trace_export")

# The exporter accepted the batch; the cursor row that records it is not yet appended.
# Recovered by the next pass re-reading the same steps from the unmoved cursor and re-sending them.
_CP_TRACE_AFTER_EXPORT_BEFORE_CURSOR = crashpoint(
    "trace.after-export.before-cursor",
    "the exporter accepted the batch; the cursor row that records it is not yet appended",
)

_FAILED: HubEventKind = "trace-export-failed"
_RECOVERED: HubEventKind = "trace-export-recovered"
_SKIPPED: HubEventKind = "trace-window-skipped"


def _key_detail(key: CursorKey) -> dict[str, object]:
    return {"at": iso_utc(key.at), "chunk_id": key.chunk_id, "epoch": key.epoch, "decision_id": key.decision_id}


class TraceExportSweep:
    """Select, assemble, export, advance — the cursor moves only once the exporter accepts."""

    def __init__(
        self,
        *,
        steps: IWriteTraceCursor,
        exporter: ITraceExporter,
        events: HubEventLogService,
        clock: IClock,
        config: TracingConfig | Callable[[], TracingConfig],
    ) -> None:
        self._steps = steps
        self._exporter = exporter
        self._events = events
        self._clock = clock
        self._config = config if callable(config) else lambda: config
        initial = self._config()
        # A restart mid-outage must not announce the same failure again.
        self._latch = OutageLatch(
            timedelta(seconds=initial.sweep_seconds), lambda: steps.newest_export_latch() == _FAILED
        )
        self._cursor_started = False

    @property
    def steps(self) -> IWriteTraceCursor:
        return self._steps

    def sweep(self) -> None:
        config = self._config()
        self._latch.set_base(timedelta(seconds=config.sweep_seconds))
        now = self._clock.now()
        if not self._latch.is_due(now):
            return
        newest = self._steps.newest_cursor()
        if not self._cursor_started:
            jump = first_pass_jump(
                newest.position if newest else None, now, timedelta(seconds=config.max_lag_seconds), key=CursorKey
            )
            if jump is not None:
                self._jump(jump, now)
                self._cursor_started = True
                return
            self._cursor_started = True
        assert newest is not None  # the first pass always leaves a cursor row behind
        cursor = newest.position
        window = read_window(self._steps, cursor, now - timedelta(seconds=config.settle_seconds), config.batch_limit)
        oldest = window.items[0].key.at if window.items else None
        lag_jump = lag_cap_jump(cursor, oldest, now, timedelta(seconds=config.max_lag_seconds))
        if lag_jump is not None:
            self._jump(lag_jump, now)
            return
        if not window.items:
            if window.position != cursor:
                self._steps.append_cursor(TraceCheckpoint(window.position, 0, now))
            return
        spans = assemble_window(window)
        if not self._export(spans):
            self._failed(now, len(window.items))
            return
        _CP_TRACE_AFTER_EXPORT_BEFORE_CURSOR.reached()
        self._steps.append_cursor(TraceCheckpoint(window.position, len(spans), self._clock.now()))
        self._recovered()
        _log.info(
            "trace export sweep completed",
            steps=len(window.closed_steps()),
            chunks=len(window.finished_chunks()),
            spans=len(spans),
        )

    def _export(self, spans: tuple[FinishedSpan, ...]) -> bool:
        try:
            return self._exporter.export(spans)
        except Exception:
            _log.exception("trace exporter raised", spans=len(spans))
            return False

    def _failed(self, now: datetime, items: int) -> None:
        opens = self._latch.failed(now)
        _log.warning(
            "trace export failed",
            items=items,
            failures=self._latch.failures,
            retry_in=self._latch.retry_in.total_seconds(),
        )
        if opens:
            self._record(
                _FAILED, "fleet trace export failed; the cursor holds and the sweep retries with backoff", None
            )

    def _recovered(self) -> None:
        if self._latch.succeeded():
            self._record(_RECOVERED, "fleet trace export recovered; held steps are being told", None)

    def _jump(self, jump: CursorJump[CursorKey], now: datetime) -> None:
        since = jump.skipped_from
        unsent = None if since is None else oldest_unsent(self._steps, since, jump.to.at - timedelta(microseconds=1))
        self._steps.append_cursor(TraceCheckpoint(jump.to, 0, now))
        if since is not None and unsent is not None:
            self._record(
                _SKIPPED,
                f"fleet trace cursor jumped ({jump.reason.value}); the skipped window is told only by replay",
                {"reason": jump.reason.value, "since": _key_detail(since), "until": iso_utc(jump.to.at)},
            )

    def _record(self, kind: HubEventKind, message: str, detail: Mapping[str, object] | None) -> None:
        self._events.record(
            kind=kind,
            message=message,
            detail=detail,
            at=self._clock.now(),
        )
