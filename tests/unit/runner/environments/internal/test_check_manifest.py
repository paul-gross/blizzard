"""``check_manifest`` binds a workspace and its worktrees by inode, comparing their device live."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import pytest

from winter_fleet.runner.environments.checks import ICheckInspection
from winter_fleet.runner.environments.internal import check_manifest


@dataclass
class _Inspection:
    """Each directory's live ``(device, inode)``, keyed by name; the device is shared unless overridden."""

    device: int = 54
    inodes: dict[str, int] = field(default_factory=lambda: {"env": 100, "repo": 200})
    devices: dict[str, int] = field(default_factory=dict[str, int])
    profile: object = None

    def directory(self, path: Path) -> tuple[int, int]:
        return self.devices.get(path.name, self.device), self.inodes[path.name]


def _as(inspection: _Inspection) -> ICheckInspection:
    return cast(ICheckInspection, inspection)


def _env(tmp_path: Path) -> Path:
    (tmp_path / "env" / "repo").mkdir(parents=True)
    return tmp_path / "env"


def test_capture_records_inodes_only(tmp_path: Path) -> None:
    env = _env(tmp_path)
    check_manifest.capture(env, ["repo"], _as(_Inspection()))

    assert json.loads(check_manifest.manifest_path(env).read_text()) == {".": 100, "repo": 200}


def test_a_device_change_keeps_the_binding_and_returns_live_identities(tmp_path: Path) -> None:
    env = _env(tmp_path)
    check_manifest.capture(env, ["repo"], _as(_Inspection()))

    held = check_manifest.validate(env, _as(_Inspection(device=40)))

    assert held == {env.absolute(): (40, 100), env.absolute() / "repo": (40, 200)}


def test_a_manifest_from_an_earlier_release_still_validates_after_a_device_change(tmp_path: Path) -> None:
    env = _env(tmp_path)
    path = check_manifest.manifest_path(env)
    path.parent.mkdir()
    path.write_text(json.dumps({".": [54, 100], "repo": [54, 200]}))

    held = check_manifest.validate(env, _as(_Inspection(device=40)))

    assert held[env.absolute() / "repo"] == (40, 200)


@pytest.mark.parametrize(
    "live",
    [_Inspection(inodes={"env": 100, "repo": 201}), _Inspection(devices={"repo": 41})],
    ids=["another-inode", "another-device-than-the-workspace"],
)
def test_a_replaced_worktree_is_refused(tmp_path: Path, live: _Inspection) -> None:
    env = _env(tmp_path)
    check_manifest.capture(env, ["repo"], _as(_Inspection()))

    with pytest.raises(RuntimeError, match="check binding replaced"):
        check_manifest.validate(env, _as(live))
