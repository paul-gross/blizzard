"""A stored mark as every view carries it."""

from __future__ import annotations

from winter_fleet.foundation.marks import Mark
from winter_fleet.wire.mark import MarkView


def mark_view(mark: Mark) -> MarkView:
    return MarkView(emoji=mark.emoji, icon_digest=mark.icon_digest)


def optional_mark_view(mark: Mark | None) -> MarkView | None:
    """``mark``'s view, or ``None`` for an unmarked record."""
    return None if mark is None else mark_view(mark)
