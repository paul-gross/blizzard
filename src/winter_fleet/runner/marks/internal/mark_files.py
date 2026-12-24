"""Filesystem adapter for the mark image files (package-private)."""

from __future__ import annotations

from pathlib import Path

from winter_fleet.runner.marks.images import IReadMarkFiles, MarkImageUnusable
from winter_fleet.runner.marks.model import MarkFilesRoot


class HostMarkFiles:
    """Image files on the host, a relative path taken from ``root``."""

    def __init__(self, root: MarkFilesRoot) -> None:
        self._root = root.path

    def read(self, icon_file: str, *, limit: int) -> bytes:
        try:
            path = self._root / Path(icon_file).expanduser()
            if not path.is_file():
                raise MarkImageUnusable(f"no file at {path}")
            with path.open("rb") as image:
                return image.read(limit)
        except (OSError, RuntimeError, ValueError) as exc:
            # A home that does not resolve is a RuntimeError, a path the OS cannot take a ValueError.
            raise MarkImageUnusable(f"{icon_file} cannot be read: {exc}") from exc


_mark_files_conforms: type[IReadMarkFiles] = HostMarkFiles
