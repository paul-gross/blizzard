"""Acquisition evidence lives outside the directories it identifies."""

import json
from collections.abc import Iterable
from pathlib import Path
from tempfile import NamedTemporaryFile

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
    identities = {".": inspection.directory(root)}
    for relative in repos:
        identities[relative] = inspection.directory(_directory(root, relative))
    path = manifest_path(root)
    path.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete_on_close=False) as pending:
        json.dump(identities, pending)
        pending.close()
        Path(pending.name).replace(path)


def validate(workdir: Path, inspection: ICheckInspection) -> dict[Path, tuple[int, int]]:
    root = workdir.absolute()
    try:
        recorded = as_table(json.loads(manifest_path(root).read_text()))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{root.name}: missing or unreadable check manifest") from exc
    if not recorded or "." not in recorded:
        raise RuntimeError(f"{root.name}: invalid check manifest")
    identities: dict[Path, tuple[int, int]] = {}
    for relative, expected in recorded.items():
        directory = _directory(root, relative)
        identity = inspection.directory(directory)
        if list(identity) != expected:
            raise RuntimeError(f"{directory.name}: check binding replaced")
        identities[directory] = identity
    return identities
