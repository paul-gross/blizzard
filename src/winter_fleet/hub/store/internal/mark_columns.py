"""The two columns a marked row stores its mark in."""

from __future__ import annotations

from winter_fleet.foundation.marks import Mark


def mark_columns(mark: Mark | None) -> dict[str, str | None]:
    return {
        "emoji": None if mark is None else mark.emoji,
        "icon_digest": None if mark is None else mark.icon_digest,
    }
