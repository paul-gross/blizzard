"""Reset: moves one dataset's cursor to an instant the operator names, and records the moved window.

Contract: ``blizzard-product:/delivered/fact-egress/steps/spec/export.md`` §Operator surface and §Delivery semantics.
The move is one appended cursor row."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.egress_reset import EgressResetDirection
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.observability.egress.config import EgressConfig
from winter_fleet.hub.domain.observability.egress.event_rows import ExportPaths, missing_key_reason
from winter_fleet.hub.domain.observability.egress.lifecycle import ExportVerb, export_allows
from winter_fleet.hub.domain.observability.egress.repository import (
    EgressCheckpoint,
    EventsPosition,
    IWriteEgressCursor,
    UsagePosition,
)
from winter_fleet.hub.domain.observability.egress.schema import EVENTS_SCHEMA, INVOCATIONS_SCHEMA, STEPS_SCHEMA
from winter_fleet.hub.domain.observability.hub_events import HubEventLogService
from winter_fleet.hub.domain.observability.tracing.cursor import CursorKey


class ResetRefused(ValueError):
    """The dataset is not configured, or the instant is in the future."""


class ResetUnavailable(Exception):
    """The export is off or rejected, so there is no cursor to move."""


@domain_model
@dataclass(frozen=True)
class ResetResult:
    """``previous`` is where the dataset stood, ``None`` before its first pass; ``direction`` says whether the
    window between was ``skipped`` (the cursor moved forward) or ``repeated`` (it moved back)."""

    dataset: str
    previous: datetime | None
    moved_to: datetime
    direction: EgressResetDirection


class EgressReset:
    def __init__(
        self,
        *,
        egress: IWriteEgressCursor,
        events: HubEventLogService,
        clock: IClock,
        config: EgressConfig | Callable[[], EgressConfig],
        active: bool,
        missing_path_key: str | None = None,
        exported_paths: Callable[[], ExportPaths] | None = None,
    ) -> None:
        self._egress = egress
        self._events = events
        self._clock = clock
        self._config = config if callable(config) else lambda: config
        self._active = active
        self._missing_path_key = missing_path_key
        self._exported_paths = exported_paths

    def reset(self, dataset: str, to: datetime) -> ResetResult:
        exported = self._exported_paths() if self._exported_paths is not None else None
        config = exported.config if exported is not None else self._config()
        missing_path_key = exported.missing_key_env if exported is not None else self._missing_path_key
        now = self._clock.now()
        require_resettable(
            dataset,
            to,
            active=self._active,
            datasets=config.datasets,
            now=now,
            missing_path_key=missing_path_key,
        )
        checkpoint = plan_reset(dataset, to, now=now)
        predecessor = self._egress.reset_cursor(checkpoint)
        result = reset_result(dataset, predecessor, to, now=now, settle=timedelta(seconds=config.settle_seconds))
        self._events.record(
            kind="egress-cursor-reset",
            message=f"fact egress {dataset} cursor reset; the window was {result.direction}",
            detail={
                "dataset": dataset,
                "from": iso_utc(result.previous) if result.previous is not None else None,
                "to": iso_utc(to),
                "direction": result.direction,
            },
            at=now,
        )
        return result


def require_resettable(
    dataset: str,
    to: datetime,
    *,
    active: bool,
    datasets: Sequence[str],
    now: datetime,
    missing_path_key: str | None = None,
) -> None:
    """Refuse a reset the export cannot honour — the export off first, then the events dataset while
    its path hash key is missing, then a dataset it does not write, then a ``to`` in the future. Any
    past ``to`` is accepted, the standing position included."""
    if not export_allows(ExportVerb.RESET, wired=active):
        raise ResetUnavailable("the egress export is not configured; there is no cursor to reset")
    if dataset == EVENTS_SCHEMA.name and missing_path_key is not None:
        raise ResetRefused(missing_key_reason(missing_path_key))
    if dataset not in datasets:
        raise ResetRefused(f"dataset {dataset!r} is not configured; the export writes {', '.join(datasets)}")
    if to > now:
        raise ResetRefused("to must not be in the future")


def plan_reset(dataset: str, to: datetime, *, now: datetime) -> EgressCheckpoint:
    """Construct the checkpoint without reading the predecessor."""
    return _moved(dataset, to, now)


def reset_result(
    dataset: str, cursor: EgressCheckpoint | None, to: datetime, *, now: datetime, settle: timedelta
) -> ResetResult:
    """Describe the window relative to the predecessor committed before this reset."""
    previous = cursor.position if cursor is not None else None
    standing = previous if previous is not None else now - settle
    direction: EgressResetDirection = "skipped" if to > standing else "repeated"
    return ResetResult(dataset, previous, to, direction)


def _moved(dataset: str, to: datetime, now: datetime) -> EgressCheckpoint:
    """``dataset``'s cursor at ``to``: before every fact at or after it, in that dataset's own order."""
    if dataset == STEPS_SCHEMA.name:
        return EgressCheckpoint(dataset, CursorKey.opening(to), UsagePosition(to), 0, (), now)
    if dataset == INVOCATIONS_SCHEMA.name:
        return EgressCheckpoint(dataset, None, UsagePosition(to), 0, (), now)
    if dataset == EVENTS_SCHEMA.name:
        return EgressCheckpoint(dataset, None, UsagePosition(to), 0, (), now, EventsPosition(to))
    raise ResetRefused(f"no cursor to reset for dataset {dataset!r}")
