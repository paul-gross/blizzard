"""Prepare the Winter launcher and the locked development clients for the Fleet parity suites.

A tag whose tree carries the root launcher pins, and a job that opts in to them, install the pinned published launcher
and never fetch Winter source. Everything else builds the launcher from the pinned source commit. Either way
`target-triple` beside the launcher names the triple its packages must be built for.
"""

import fcntl
import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

from fleet_archive import ArchiveError
from fleet_launcher import (
    GitHub,
    Pins,
    PublicGitHub,
    download_launcher,
    launcher_name,
    read_launcher,
    read_pins,
    verify_launcher,
)
from fleet_release import native_target

PIN = "0f2ac79ccc1529e3061c30973ede10e1eb7f5650"
OPT_IN = "BLIZZARD_FLEET_PINNED_LAUNCHER"
ROOT_PINS = "fleet-cli-release.toml"


def pins_path(repository: Path, environ: Mapping[str, str]) -> Path | None:
    """The pin file whose published launcher this run installs, or None to build the launcher from source."""
    pinned = environ.get(OPT_IN) == "1"
    marker = repository / ROOT_PINS
    if environ.get("GITHUB_REF_TYPE") == "tag":
        if pinned:
            raise ArchiveError(OPT_IN, "a tag resolves its launcher from its own tree, never from an opt-in")
        return marker if marker.exists() else None
    if not pinned:
        return None
    if not marker.is_file():
        raise ArchiveError(OPT_IN, f"no root {ROOT_PINS} to install the pinned launcher from")
    return marker


def _replace(path: Path, data: bytes, mode: int) -> None:
    """Swap `path` atomically: the old file may be running, or hard-linked into Cargo's `deps/`."""
    staged = path.with_name(path.name + ".new")
    staged.unlink(missing_ok=True)
    staged.write_bytes(data)
    staged.chmod(mode)
    staged.replace(path)


def _verified_archive(pins: Pins, target: str, kept: Path, github: GitHub) -> bytes:
    if kept.is_file():
        data = kept.read_bytes()
        with suppress(ArchiveError):
            verify_launcher(pins, target, data)
            return data
    data = download_launcher(pins, target, github)
    kept.parent.mkdir(parents=True, exist_ok=True)
    _replace(kept, data, 0o644)
    return data


def _launcher_paths(root: Path) -> tuple[Path, Path]:
    """The launcher, and the file beside it from which packaging reads the launcher's triple."""
    launcher = root / "launcher/debug/winter"
    return launcher, launcher.with_name("target-triple")


def _install_released(pins: Pins, root: Path, github: GitHub) -> None:
    target = native_target()
    executable = read_launcher(
        _verified_archive(pins, target, root / "released" / launcher_name(target), github), target
    )
    launcher, triple = _launcher_paths(root)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    # A launcher that is already right stays in place: parallel workers package and launch from it outside the lock.
    if not (launcher.is_file() and os.access(launcher, os.X_OK) and launcher.read_bytes() == executable):
        triple.unlink(missing_ok=True)
        _replace(launcher, executable, 0o755)
    _replace(triple, f"{target}\n".encode(), 0o644)


def _source_tree(repository: Path, root: Path, environ: Mapping[str, str]) -> Path:
    source = root / PIN
    if source.exists():
        return source
    local = environ.get("WINTER_SOURCE")
    repo = Path(local) if local else root / "source"
    if not local:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        fetch = ["git", "-C", str(repo), "fetch", "--depth=1", "https://github.com/c5xlabs/winter.git", PIN]
        subprocess.run(fetch, check=True)
    temp = root / "unpack"
    shutil.rmtree(temp, ignore_errors=True)
    temp.mkdir()
    archive = subprocess.run(
        ["git", "-C", str(repo), "archive", PIN], cwd=repository, check=True, stdout=subprocess.PIPE
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(temp)], input=archive, check=True)
    temp.rename(source)
    return source


def _host_triple(repository: Path) -> str:
    version = subprocess.run(["rustc", "-vV"], cwd=repository, check=True, capture_output=True, text=True).stdout
    for line in version.splitlines():
        if line.startswith("host: "):
            return line.removeprefix("host: ")
    raise ArchiveError("rustc -vV", "no host triple")


def _build_from_source(repository: Path, root: Path, environ: Mapping[str, str]) -> None:
    source = _source_tree(repository, root, environ)
    target = _host_triple(repository)
    launcher, triple = _launcher_paths(root)
    released = root / "released"
    # A released launcher must not survive beside a host triple; Cargo puts its own build back.
    if released.exists() or not triple.is_file() or triple.read_text().strip() != target:
        triple.unlink(missing_ok=True)
        launcher.unlink(missing_ok=True)
        shutil.rmtree(released, ignore_errors=True)
    build = ["cargo", "build", "--locked", "--manifest-path", str(source / "Cargo.toml"), "-p", "winter"]
    subprocess.run([*build, "--target-dir", str(root / "launcher")], cwd=repository, check=True)
    _replace(triple, f"{target}\n".encode(), 0o644)


def setup(repository: Path, environ: Mapping[str, str], github: GitHub) -> str:
    """Install or build the launcher, build the locked clients and return the workspace version."""
    root = repository / "target/fleet"
    root.mkdir(parents=True, exist_ok=True)
    with (root / "setup.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pins = pins_path(repository, environ)
        if pins:
            _install_released(read_pins(pins), root, github)
        else:
            _build_from_source(repository, root, environ)
        subprocess.run(
            ["cargo", "build", "--locked", "--workspace", "--target-dir", "target"], cwd=repository, check=True
        )
    return tomllib.loads((repository / "Cargo.toml").read_text())["workspace"]["package"]["version"]


def main() -> int:
    try:
        version = setup(Path(__file__).resolve().parents[1], os.environ, PublicGitHub())
    except (ArchiveError, ValueError) as error:
        print(f"fleet-cli-setup: {error}", file=sys.stderr)
        return 1
    print(version)
    return 0
