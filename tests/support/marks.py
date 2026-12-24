"""Marks for runner tests: image bytes, and the image files read from memory."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from winter_fleet.runner.hub.mark_reports import MarkReports
from winter_fleet.runner.marks.images import IReadMarkFiles, MarkImages, MarkImageUnusable

PNG = b"\x89PNG\r\n\x1a\n" + b"png-body"
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"webp-body"


@dataclass
class FakeMarkFiles:
    """Image files by the name a setting gives them; one not held cannot be read."""

    held: dict[str, bytes] = field(default_factory=dict[str, bytes])
    reads: list[str] = field(default_factory=list[str])

    def read(self, icon_file: str, *, limit: int) -> bytes:
        self.reads.append(icon_file)
        if icon_file not in self.held:
            raise MarkImageUnusable(f"no file at {icon_file}")
        return self.held[icon_file][:limit]


_fake_mark_files_conforms: type[IReadMarkFiles] = FakeMarkFiles


def mark_images(held: Mapping[str, bytes] | None = None) -> MarkImages:
    return MarkImages(FakeMarkFiles(dict(held or {})))


def mark_reports(held: Mapping[str, bytes] | None = None) -> MarkReports:
    return MarkReports(mark_images(held))
