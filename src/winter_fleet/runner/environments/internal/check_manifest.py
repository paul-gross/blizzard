"""Acquisition evidence lives outside the directories it identifies."""

import json
from collections.abc import Iterable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

from winter_fleet.foundation.untyped import as_table
from winter_fleet.runner.environments.checks import ICheckInspection


def manifest_path(workdir: Path) -> Path:
    return workdir.parent / ".blizzard-manifests" / f"{workdir.name}.checks.json"


def _directory(root: Path, relative: str) -> Path:
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise RuntimeError(f"{root.name}: invalid check path")
    return root / relative


def capture(workdir: Path, repos: Iterable[str], inspection: ICheckInspection) -> None:
    root = workdir.absolute()
    # The inode alone: a device number can change at every mount, so `validate` compares it live.
    identities = {".": inspection.directory(root)[1]}
    for relative in repos:
        identities[relative] = inspection.directory(_directory(root, relative))[1]
    path = manifest_path(root)
    path.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete_on_close=False) as pending:
        json.dump(identities, pending)
        pending.close()
        Path(pending.name).replace(path)


def _inode(expected: object) -> object:
    """The recorded inode; a manifest from an earlier release records ``[device, inode]`` and its device is ignored."""
    if isinstance(expected, list):
        legacy = cast(list[object], expected)
        return legacy[1] if len(legacy) == 2 else None
    return expected


def validate(workdir: Path, inspection: ICheckInspection) -> dict[Path, tuple[int, int]]:
    """The live identity of each recorded directory, refused unless it has its recorded inode and sits on the
    workspace's current device."""
    root = workdir.absolute()
    try:
        recorded = as_table(json.loads(manifest_path(root).read_text()))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{root.name}: missing or unreadable check manifest") from exc
    if not recorded or "." not in recorded:
        raise RuntimeError(f"{root.name}: invalid check manifest")
    device = inspection.directory(root)[0]
    identities: dict[Path, tuple[int, int]] = {}
    for relative, expected in recorded.items():
        directory = _directory(root, relative)
        identity = inspection.directory(directory)
        if identity[0] != device or identity[1] != _inode(expected):
            raise RuntimeError(f"{directory.name}: check binding replaced")
        identities[directory] = identity
    return identities
