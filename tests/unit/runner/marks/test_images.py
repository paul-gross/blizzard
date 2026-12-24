"""The image file a mark is set to (unit tier): where its path is taken from, and which files are refused."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.support.marks import PNG, WEBP, mark_images
from winter_fleet.foundation.marks import ICON_MAX_BYTES, IconMediaType
from winter_fleet.runner.marks.images import MarkImages, MarkImageUnusable
from winter_fleet.runner.marks.internal.mark_files import HostMarkFiles
from winter_fleet.runner.marks.model import MarkFilesRoot


def test_a_relative_path_is_taken_from_the_hosts_directory_and_an_absolute_one_as_it_stands(tmp_path: Path) -> None:
    root = tmp_path / "host"
    (root / "icons").mkdir(parents=True)
    (root / "icons" / "a.png").write_bytes(PNG)
    (tmp_path / "b.webp").write_bytes(WEBP)
    images = MarkImages(HostMarkFiles(MarkFilesRoot(root)))

    relative, absolute = images.icon("icons/a.png"), images.icon(str(tmp_path / "b.webp"))

    assert (relative.media_type, relative.digest) == (IconMediaType.PNG, hashlib.sha256(PNG).hexdigest())
    assert (absolute.media_type, absolute.data) == (IconMediaType.WEBP, WEBP)


def test_an_image_of_exactly_the_limit_is_taken_and_one_byte_more_is_refused(tmp_path: Path) -> None:
    (tmp_path / "full.png").write_bytes(PNG.ljust(ICON_MAX_BYTES, b"\0"))
    (tmp_path / "over.png").write_bytes(PNG.ljust(ICON_MAX_BYTES + 1, b"\0"))
    images = MarkImages(HostMarkFiles(MarkFilesRoot(tmp_path)))

    assert len(images.icon("full.png").data) == ICON_MAX_BYTES
    with pytest.raises(MarkImageUnusable, match=f"at most {ICON_MAX_BYTES} bytes"):
        images.icon("over.png")


def test_what_cannot_be_read_as_a_png_or_webp_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "mark.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (tmp_path / "folder").mkdir()
    images = MarkImages(HostMarkFiles(MarkFilesRoot(tmp_path)))

    with pytest.raises(MarkImageUnusable, match="PNG or WebP"):
        images.icon("mark.svg")
    for unreadable in ("missing.png", "folder", "nul\0.png", "~no-such-user-here/a.png"):
        with pytest.raises(MarkImageUnusable):
            images.icon(unreadable)


def test_only_a_write_setting_an_image_is_judged_by_it() -> None:
    images = mark_images({"a.png": PNG})

    assert images.problems({"mark.icon_file": "a.png"}) == {}
    assert images.problems({"mark.emoji": "🔥", "agents": 2}) == {}
    assert images.problems({"mark.icon_file": 7}) == {}
    assert images.problems({"mark.icon_file": "gone.png"}) == {"mark.icon_file": "no file at gone.png"}
