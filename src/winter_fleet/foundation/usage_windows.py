"""The rule a subscription-usage window is admitted by — one definition, shared by both daemons."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TypedDict, TypeGuard

from winter_fleet.foundation.instants import as_utc, epoch_millis_instant, epoch_seconds_instant, iso_instant, iso_utc
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.untyped import as_mapping

# A Unix timestamp past this many seconds is read as milliseconds.
_MILLISECONDS_ABOVE = 2e10


class UsageWindowEntry(TypedDict):
    """The normalized window a sample carries and the hub stores."""

    window: str
    utilization_pct: float
    resets_at: str
    window_seconds: int


@domain_model
@dataclass(frozen=True)
class AdmittedUsageWindow:
    """One rate-limit window that passed :func:`admit_usage_window`, its reset read as UTC."""

    window: str
    utilization_pct: float
    resets_at: datetime
    window_seconds: int

    @property
    def stored(self) -> UsageWindowEntry:
        """The window's JSON object, its reset an ISO-8601 UTC instant."""
        return {
            "window": self.window,
            "utilization_pct": self.utilization_pct,
            "resets_at": iso_utc(self.resets_at),
            "window_seconds": self.window_seconds,
        }


def admit_usage_window(entry: object) -> AdmittedUsageWindow | str:
    """One window off a usage sample, or the field it is refused for: ``window`` a string,
    ``utilization_pct`` a finite number from 0 to 100, ``window_seconds`` a positive integer —
    a ``bool`` is never a number here — and ``resets_at`` an ISO-8601 instant or a Unix
    timestamp, read as UTC when naive (``bzh:utc-instants``)."""
    fields = as_mapping(entry)
    if fields is None:
        return "not an object"
    window, pct, seconds = fields.get("window"), fields.get("utilization_pct"), fields.get("window_seconds")
    if not isinstance(window, str):
        return "window"
    if not _is_number(pct) or not 0 <= pct <= 100:
        return "utilization_pct"
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds <= 0:
        return "window_seconds"
    resets_at = _instant(fields.get("resets_at"))
    if resets_at is None:
        return "resets_at"
    return AdmittedUsageWindow(window=window, utilization_pct=float(pct), resets_at=resets_at, window_seconds=seconds)


def _is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _instant(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return as_utc(value)
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return iso_instant(value)
    if not _is_number(value):
        return None
    return epoch_millis_instant(value) if abs(value) > _MILLISECONDS_ABOVE else epoch_seconds_instant(value)
