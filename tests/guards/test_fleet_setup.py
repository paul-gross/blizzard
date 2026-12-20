"""Check which launcher Fleet setup installs or builds, and the triple it records beside it."""

import hashlib
import importlib
import io
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest

from tests.support.repo_files import repo_root

_VERSION = "7.8.9"
_HOST = "x86_64-unknown-linux-gnu"
_SOURCE_BUILD = b"built from source"


@pytest.fixture
def fleet_setup(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(repo_root() / "scripts"))  # pyright: ignore[reportUnknownMemberType] -- pytest's untyped path parameter
    module = importlib.import_module("fleet_setup")
    monkeypatch.setattr(module, "native_target", lambda: "x86_64-unknown-linux-musl")
    return module


def _archive(target: str) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz") as tar:
        script = f"released for {target}".encode()
        info = tarfile.TarInfo(f"winter-{target}/winter")
        info.size = len(script)
        tar.addfile(info, io.BytesIO(script))
    return raw.getvalue()


_MUSL = "x86_64-unknown-linux-musl"


class _GitHub:
    def __init__(self) -> None:
        self.data = _archive(_MUSL)
        self.downloads: list[str] = []

    def rest(self, url: str) -> tuple[Any, str | None]:
        raise AssertionError(f"setup trusts the pinned hash only: {url}")

    def download(self, url: str) -> bytes:
        self.downloads.append(url)
        return self.data

    def attested_runs(self, path: Path, tag: str, source_sha: str) -> list[str]:
        raise AssertionError("setup needs no token")


def _pins(digest: str) -> str:
    targets = (_MUSL, "aarch64-unknown-linux-musl", "x86_64-apple-darwin", "aarch64-apple-darwin")
    digests = "".join(f'"{target}" = "{digest}"\n' for target in targets)
    return (
        f'schema = 2\npublisher = "paul-gross/blizzard"\nlauncher = "1.2.3"\nsource_sha = "{"a" * 40}"\n'
        f'run = "https://github.com/c5xlabs/winter/actions/runs/77"\noffline = false\n[sha256]\n{digests}'
    )


class _Tree:
    """A temporary checkout; every subprocess is recorded, and only Cargo and rustc are allowed to answer."""

    def __init__(self, fleet_setup: Any, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.setup_module, self.root, self.github = fleet_setup, root, _GitHub()
        self.commands: list[list[str]] = []
        (root / "Cargo.toml").write_text(f'[workspace.package]\nversion = "{_VERSION}"\n')
        self.pin(root / "fleet-cli-release.toml")
        monkeypatch.setattr(fleet_setup.subprocess, "run", self.run)

    def pin(self, path: Path, digest: str | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_pins(digest or hashlib.sha256(self.github.data).hexdigest()))

    def run(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        assert command[0] in {"cargo", "rustc"}, f"unexpected command: {command}"
        if command[:2] == ["cargo", "build"] and "-p" in command:
            self.build_launcher()
        return subprocess.CompletedProcess(command, 0, f"rustc 1\nhost: {_HOST}\n")

    def build_launcher(self) -> None:
        """As Cargo does: the output is a hard link to the artifact under `deps/`, re-linked only when it is not."""
        self.deps.parent.mkdir(parents=True, exist_ok=True)
        if not self.deps.exists():
            self.deps.write_bytes(_SOURCE_BUILD)
        if not (self.launcher.exists() and self.launcher.samefile(self.deps)):
            self.launcher.unlink(missing_ok=True)
            self.launcher.hardlink_to(self.deps)

    def setup(self, **environ: str) -> str:
        return self.setup_module.setup(self.root, environ, self.github)

    @property
    def launcher(self) -> Path:
        return self.root / "target/fleet/launcher/debug/winter"

    @property
    def deps(self) -> Path:
        return self.launcher.with_name("deps") / "winter"

    @property
    def triple(self) -> Path:
        return self.launcher.with_name("target-triple")

    def installed(self) -> tuple[bytes, str]:
        assert self.triple.stat().st_mtime_ns >= self.launcher.stat().st_mtime_ns
        return self.launcher.read_bytes(), self.triple.read_text().strip()


@pytest.fixture
def tree(fleet_setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Tree:
    return _Tree(fleet_setup, tmp_path, monkeypatch)


_RELEASED = (f"released for {_MUSL}".encode(), _MUSL)
_TAG = {"GITHUB_REF_TYPE": "tag"}
_PINNED = {"BLIZZARD_FLEET_PINNED_LAUNCHER": "1"}
_ROOT = "fleet-cli-release.toml"


@pytest.mark.parametrize(
    ("environ", "marked", "expected"),
    [
        (_TAG, True, _ROOT),
        (_TAG, False, None),
        ({**_TAG, "BLIZZARD_FLEET_PINNED_LAUNCHER": ""}, True, _ROOT),
        (_PINNED, True, _ROOT),
        ({}, True, None),
        ({"GITHUB_REF_TYPE": "branch", "BLIZZARD_FLEET_PINNED_LAUNCHER": ""}, True, None),
    ],
)
def test_the_event_and_the_pins_resolve_the_mode(
    fleet_setup: Any, tmp_path: Path, environ: dict[str, str], marked: bool, expected: str | None
) -> None:
    if marked:
        (tmp_path / _ROOT).touch()

    assert fleet_setup.pins_path(tmp_path, environ) == (tmp_path / expected if expected else None)


@pytest.mark.parametrize("marked", (True, False))
def test_a_tag_never_takes_the_opt_in(tree: _Tree, marked: bool) -> None:
    if not marked:
        (tree.root / _ROOT).unlink()

    with pytest.raises(tree.setup_module.ArchiveError, match="never from an opt-in"):
        tree.setup(**_TAG, **_PINNED)
    assert not tree.commands and not tree.github.downloads


@pytest.mark.parametrize("leftover", (None, "packaging/fleet-cli/launcher.toml"))
def test_the_opt_in_without_root_pins_falls_back_to_nothing(tree: _Tree, leftover: str | None) -> None:
    (tree.root / _ROOT).unlink()
    if leftover:
        tree.pin(tree.root / leftover)

    with pytest.raises(tree.setup_module.ArchiveError, match=f"no root {_ROOT}"):
        tree.setup(**_PINNED)
    assert not tree.commands and not tree.github.downloads


def test_a_marked_tag_sets_up_with_source_access_refused(tree: _Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    tree.pin(tree.root / _ROOT)
    monkeypatch.setenv("PATH", "")

    version = tree.setup(**_TAG, WINTER_SOURCE=str(tree.root / "absent"))

    assert version == _VERSION
    assert tree.installed() == _RELEASED
    assert tree.launcher.stat().st_mode & 0o111
    assert tree.commands == [["cargo", "build", "--locked", "--workspace", "--target-dir", "target"]]


@pytest.mark.parametrize(
    ("digest", "text", "reason"),
    [("0" * 64, None, "downloaded bytes are"), (None, "schema = 2\n", "exactly the keys")],
)
def test_bad_pins_install_nothing(tree: _Tree, digest: str | None, text: str | None, reason: str) -> None:
    tree.pin(tree.root / _ROOT, digest)
    if text:
        (tree.root / _ROOT).write_text(text)

    with pytest.raises(tree.setup_module.ArchiveError, match=reason):
        tree.setup(**_PINNED)
    assert not tree.launcher.exists() and not tree.triple.exists()


def test_repeated_setup_keeps_the_download_and_restores_a_tampered_launcher(tree: _Tree) -> None:
    tree.setup(**_PINNED)
    inode = tree.launcher.stat().st_ino
    tree.setup(**_PINNED)
    assert tree.launcher.stat().st_ino == inode, "a launcher that is already right is left in place"

    tree.launcher.write_bytes(b"tampered")
    tree.setup(**_PINNED)

    assert tree.installed() == _RELEASED
    assert len(tree.github.downloads) == 1


def test_a_tampered_kept_archive_is_downloaded_again(tree: _Tree) -> None:
    tree.setup(**_PINNED)
    (tree.root / f"target/fleet/released/winter-{_MUSL}.tar.xz").write_bytes(b"tampered")

    tree.setup(**_PINNED)

    assert tree.installed() == _RELEASED
    assert len(tree.github.downloads) == 2


def test_each_mode_switch_leaves_that_modes_launcher_and_triple(tree: _Tree) -> None:
    (tree.root / f"target/fleet/{tree.setup_module.PIN}").mkdir(parents=True)
    tree.setup(**_PINNED)
    assert tree.installed() == _RELEASED

    tree.setup()
    assert tree.installed() == (_SOURCE_BUILD, _HOST)

    tree.setup(**_PINNED)
    assert tree.installed() == _RELEASED
    assert tree.deps.read_bytes() == _SOURCE_BUILD, "the install wrote into Cargo's copy"


@pytest.mark.parametrize("environ", (_PINNED, {}), ids=("released", "source"))
def test_repeated_setup_never_removes_what_packaging_reads(
    tree: _Tree, monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]
) -> None:
    """Parallel workers package outside the setup lock, so even a momentary removal would refuse them."""
    (tree.root / f"target/fleet/{tree.setup_module.PIN}").mkdir(parents=True)
    tree.setup(**environ)
    removed: list[Path] = []
    unlink = Path.unlink

    def record(path: Path, missing_ok: bool = False) -> None:
        removed.append(path)
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", record)
    tree.setup(**environ)

    assert not {tree.launcher, tree.triple} & set(removed)


def test_a_source_build_removes_a_released_launcher_that_shares_the_host_triple(
    tree: _Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS the released and the host triple are the same, so the triple alone cannot show the switch."""
    (tree.root / f"target/fleet/{tree.setup_module.PIN}").mkdir(parents=True)
    tree.setup(**_PINNED)
    tree.triple.write_text(f"{_HOST}\n")
    seen: list[bool] = []
    answer = tree.run

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "-p" in command:
            seen.append(tree.launcher.exists() or tree.triple.exists())
        return answer(command, **kwargs)

    monkeypatch.setattr(tree.setup_module.subprocess, "run", run)
    tree.setup()

    assert seen == [False]
    assert tree.installed() == (_SOURCE_BUILD, _HOST)
