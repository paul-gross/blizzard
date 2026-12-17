"""Check that ``scripts/fleet-cli-package`` builds its cache entry for the launcher's recorded triple."""

import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_TRIPLE = "x86_64-unknown-linux-musl"


def _tree(root: Path, triple: str | None) -> Path:
    (root / "scripts").mkdir()
    shutil.copy(repo_root() / "scripts/fleet-cli-package", root / "scripts/fleet-cli-package")
    hub = root / "target/debug/winter-hub"
    hub.parent.mkdir(parents=True)
    hub.write_text("#!/bin/sh\necho 'winter-hub 7.8.9'\n")
    hub.chmod(0o755)
    launcher = root / "target/fleet/launcher/debug/winter"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    if triple is not None:
        launcher.with_name("target-triple").write_text(triple)
    return launcher


def _package(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(root / "scripts/fleet-cli-package"), "hub"],
        env=dict(os.environ, XDG_CACHE_HOME=str(root / "cache")),
        capture_output=True,
        text=True,
    )


def test_the_cache_path_and_manifest_take_the_launchers_triple(tmp_path: Path) -> None:
    _tree(tmp_path, f"{_TRIPLE}\n")

    result = _package(tmp_path)

    assert result.returncode == 0, result.stderr
    entry = tmp_path / "cache/winter/versions/hub/7.8.9" / _TRIPLE
    assert tomllib.loads((entry / "component.toml").read_text())["target"] == _TRIPLE
    assert (entry / "winter-hub").exists()


@pytest.mark.parametrize(
    ("triple", "reason"),
    [(None, "no "), ("", "malformed"), ("../escape\n", "malformed"), (f"{_TRIPLE}\nextra\n", "malformed")],
)
def test_a_missing_or_malformed_triple_writes_nothing(tmp_path: Path, triple: str | None, reason: str) -> None:
    _tree(tmp_path, triple)

    result = _package(tmp_path)

    assert result.returncode == 1 and reason in result.stderr, result.stderr
    assert not (tmp_path / "cache").exists()


def test_a_missing_launcher_is_named_and_writes_nothing(tmp_path: Path) -> None:
    launcher = _tree(tmp_path, f"{_TRIPLE}\n")
    launcher.unlink()

    result = _package(tmp_path)

    assert result.returncode == 1 and f"no {launcher.relative_to(tmp_path)};" in result.stderr, result.stderr
    assert not (tmp_path / "cache").exists()


def test_a_triple_older_than_its_launcher_writes_nothing(tmp_path: Path) -> None:
    launcher = _tree(tmp_path, f"{_TRIPLE}\n")
    os.utime(launcher.with_name("target-triple"), (1, 1))

    result = _package(tmp_path)

    assert result.returncode == 1 and "stale" in result.stderr, result.stderr
    assert not (tmp_path / "cache").exists()
