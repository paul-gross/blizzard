"""``WorkerScratchDirs`` recognizes its directories across a device-number change, such as a reboot on btrfs."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs
from winter_fleet.runner.process.worker_scratch import ScratchOwnershipMismatchError

_RUNNER, _LEASE = "rn_1111ABCD", "lease_1111WXYZ"


def _record(root: Path) -> Path:
    return root / ".owners" / "r-abcd" / "l-wxyz.json"


def _redevice(root: Path, *fields: str) -> None:
    """Rewrite ``fields`` as an earlier release recorded them — ``dev:ino`` — under a device number that is not
    the live one, as after a remount."""
    record = _record(root)
    value = json.loads(record.read_text())
    for field in fields:
        value[field] = f"{os.lstat(root).st_dev + 7}:{value[field].rsplit(':', 1)[-1]}"
    record.write_text(json.dumps(value))


def test_ensure_records_no_device_number(tmp_path: Path) -> None:
    path = Path(WorkerScratchDirs(str(tmp_path), _RUNNER).ensure(_LEASE))

    assert json.loads(_record(tmp_path).read_text())["directory"] == str(path.lstat().st_ino)


@pytest.mark.parametrize("marker", [True, False])
def test_resume_and_cleanup_survive_a_device_change(tmp_path: Path, marker: bool) -> None:
    dirs = WorkerScratchDirs(str(tmp_path), _RUNNER)
    path = Path(dirs.ensure(_LEASE))
    (path / "notes").write_text("draft")
    if not marker:
        (path / ".owner").unlink()
    _redevice(tmp_path, "directory")

    restarted = WorkerScratchDirs(str(tmp_path), _RUNNER)
    assert restarted.ensure(_LEASE) == str(path)
    assert (path / "notes").read_text() == "draft"
    _redevice(tmp_path, "directory")
    assert restarted.sweep_orphans(set(), strict=True) == 1
    assert not path.exists() and not _record(tmp_path).exists()


def test_marked_deletion_survives_a_device_change(tmp_path: Path) -> None:
    dirs = WorkerScratchDirs(str(tmp_path), _RUNNER)
    path = Path(dirs.ensure(_LEASE))
    with patch("winter_fleet.runner.process.internal.worker_scratch_dirs.os.rename", side_effect=OSError("crash")):
        dirs.remove(_LEASE)
    _redevice(tmp_path, "directory", "deleting")

    assert WorkerScratchDirs(str(tmp_path), _RUNNER).sweep_orphans(set(), strict=True) == 1
    assert not path.exists()


def test_moved_deletion_survives_a_device_change(tmp_path: Path) -> None:
    dirs = WorkerScratchDirs(str(tmp_path), _RUNNER)
    Path(dirs.ensure(_LEASE))
    with patch("winter_fleet.runner.process.internal.worker_scratch_dirs.shutil.rmtree", side_effect=OSError("crash")):
        dirs.remove(_LEASE)
    tombstone = next((tmp_path / ".owners" / "r-abcd").glob(".deleting-*"))
    (tombstone / ".owner").unlink()
    _redevice(tmp_path, "directory", "deleting")

    assert WorkerScratchDirs(str(tmp_path), _RUNNER).sweep_orphans(set(), strict=True) == 1
    assert not tombstone.exists()


def _on_another_device(target: Path) -> Callable[[Path], os.stat_result]:
    lstat = Path.lstat

    def fake(self: Path) -> os.stat_result:
        info = lstat(self)
        if self != target:
            return info
        values = list(info)
        values[stat_dev_index] = info.st_dev + 1
        return os.stat_result(values)

    stat_dev_index = 2  # (mode, ino, dev, ...)
    return fake


def test_a_directory_on_another_device_than_its_parent_is_refused_and_kept(tmp_path: Path) -> None:
    dirs = WorkerScratchDirs(str(tmp_path), _RUNNER)
    path = Path(dirs.ensure(_LEASE))
    (path / "notes").write_text("data")

    with patch.object(Path, "lstat", _on_another_device(path)):
        with pytest.raises(ScratchOwnershipMismatchError) as refused:
            dirs.ensure(_LEASE)
        assert refused.value.path == path
        assert dirs.sweep_orphans(set()) == 0
    assert (path / "notes").read_text() == "data"


def test_a_directory_with_another_inode_raises_the_typed_mismatch(tmp_path: Path) -> None:
    dirs = WorkerScratchDirs(str(tmp_path), _RUNNER)
    path = Path(dirs.ensure(_LEASE))
    path.rename(path.with_name("displaced"))
    path.mkdir()
    (path / ".owner").write_text((path.with_name("displaced") / ".owner").read_text())

    with pytest.raises(ScratchOwnershipMismatchError):
        dirs.ensure(_LEASE)
    assert dirs.sweep_orphans(set()) == 0
    assert path.exists()
