"""The image files marks are set to: read through a port, and judged by the mark rules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Protocol

from winter_fleet.foundation.marks import ICON_MAX_BYTES, Icon, MarkRefused, icon_of

#: The settings key naming the image file, on the host's record and on a runner's.
ICON_FILE_KEY: Final = "mark.icon_file"


class MarkImageUnusable(Exception):
    """An image file that cannot be used as a mark; its text says why."""


class IReadMarkFiles(Protocol):
    def read(self, icon_file: str, *, limit: int) -> bytes:
        """At most ``limit`` bytes of the file ``icon_file`` names, a relative path taken from the host's directory.
        Raises :class:`MarkImageUnusable`."""
        ...


class MarkImages:
    """The icon an image file holds, and whether a settings write may name the file."""

    def __init__(self, files: IReadMarkFiles) -> None:
        self._files = files

    def icon(self, icon_file: str) -> Icon:
        """The icon ``icon_file`` holds; :class:`MarkImageUnusable` for a file that cannot be read or is no icon."""
        # One byte past the limit tells an oversized file from the largest icon without reading it whole.
        data = self._files.read(icon_file, limit=ICON_MAX_BYTES + 1)
        if len(data) > ICON_MAX_BYTES:
            raise MarkImageUnusable(f"{icon_file} must be at most {ICON_MAX_BYTES} bytes")
        try:
            return icon_of(data)
        except MarkRefused as exc:
            raise MarkImageUnusable(f"{icon_file} {exc.message}") from exc

    def problems(self, sets: Mapping[str, object]) -> Mapping[str, str]:
        """Why the image a write sets is refused, under its key; empty for a write that sets none, or sets one that is
        not a path, which the settings' own parse refuses."""
        icon_file = sets.get(ICON_FILE_KEY)
        if not isinstance(icon_file, str) or not icon_file.strip():
            return {}
        try:
            self.icon(icon_file)
        except MarkImageUnusable as exc:
            return {ICON_FILE_KEY: str(exc)}
        return {}
