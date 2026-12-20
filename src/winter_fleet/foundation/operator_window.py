"""The window an operator verb reads over: non-empty, no wider than the verb's maximum, and
closed in the past. The caller names its own refusal."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from winter_fleet.foundation.roles import domain_model


class WindowFault(StrEnum):
    INVERTED = "inverted"
    TOO_WIDE = "too_wide"
    FUTURE = "future"


@domain_model
@dataclass(frozen=True)
class OperatorWindow:
    """The half-open window ``[since, until)``."""

    since: datetime
    until: datetime

    def fault(self, *, max_window: timedelta | None, now: datetime) -> WindowFault | None:
        """The first bound the window breaks — inverted or empty, then too wide, then reaching
        past ``now`` — or ``None`` when it holds. No ``max_window`` is no width bound, for a caller
        that splits a range rather than refusing it."""
        if self.until <= self.since:
            return WindowFault.INVERTED
        if max_window is not None and self.until - self.since > max_window:
            return WindowFault.TOO_WIDE
        if self.until > now:
            return WindowFault.FUTURE
        return None


def fault_message(fault: WindowFault, *, max_window_name: str, max_window_seconds: int) -> str:
    """The operator-facing reason for ``fault``, naming the verb's maximum-width setting."""
    if fault is WindowFault.INVERTED:
        return "until must be after since"
    if fault is WindowFault.TOO_WIDE:
        return f"window is wider than {max_window_name} ({max_window_seconds} seconds)"
    return "until must not be in the future"
