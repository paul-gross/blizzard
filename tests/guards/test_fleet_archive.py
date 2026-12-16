"""Pack fixture builds into per-role client archives and refuse every malformed bundle before execution."""

import hashlib
import io
import lzma
import shutil
import subprocess
import sys
import tarfile
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts import fleet_archive
from scripts.fleet_archive import ROLES, TARGETS, ArchiveError, Member
from tests.support.repo_files import repo_root

_LICENSE = b"license text\n"
_NOTICES = b"third-party text\n"


def _executable(role: str) -> bytes:
    return f"#!/bin/sh\necho {role} 1.2.3\nexit 99\n".encode()


@pytest.fixture
def work(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / "bin").mkdir(parents=True)
    for role in ROLES:
        (work / "bin" / role).write_bytes(_executable(role))
        (work / "bin" / role).chmod(0o755)
    (work / "THIRD-PARTY-NOTICES.md").write_bytes(_NOTICES)
    return work


@pytest.fixture
def license_path(tmp_path: Path) -> Path:
    path = tmp_path / "LICENSE"
    path.write_bytes(_LICENSE)
    return path


def _pack(target: str, work: Path, license_path: Path) -> Path:
    out = work.parent / f"out-{target}"
    out.mkdir()
    fleet_archive.pack(target, work, out, license_path)
    return out


def _content(tar: tarfile.TarFile, info: tarfile.TarInfo) -> bytes | None:
    extracted = tar.extractfile(info) if info.isreg() else None
    return extracted.read() if extracted else None


def _text(data: bytes | None) -> str:
    assert data is not None
    return data.decode()


@pytest.mark.parametrize("target", TARGETS)
def test_pack_writes_both_role_pairs_matching_the_build_inputs(target: str, work: Path, license_path: Path) -> None:
    out = _pack(target, work, license_path)

    assert {path.name for path in out.iterdir()} == fleet_archive.bundle(target)
    for role in ROLES:
        name = f"{role}-{target}.tar.xz"
        data = (out / name).read_bytes()
        assert (out / (name + ".sha256")).read_bytes() == f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()
        root = f"{role}-{target}"
        assert lzma.decompress(data)[257:265] == b"ustar\x0000"
        with tarfile.open(out / name, mode="r:xz") as tar:
            assert all(not info.pax_headers for info in tar.getmembers())
            shape = {info.name.rstrip("/"): (info.type, info.mode, _content(tar, info)) for info in tar.getmembers()}
        assert shape == {
            root: (tarfile.DIRTYPE, 0o755, None),
            f"{root}/{role}": (tarfile.REGTYPE, 0o755, _executable(role)),
            f"{root}/LICENSE": (tarfile.REGTYPE, 0o644, _LICENSE),
            f"{root}/THIRD-PARTY-NOTICES.md": (tarfile.REGTYPE, 0o644, _NOTICES),
            f"{root}/component.toml": (tarfile.REGTYPE, 0o644, f'handoff = 1\nexecutable = "{role}"\n'.encode()),
        }
        declaration = tomllib.loads(_text(shape[f"{root}/component.toml"][2]))
        assert declaration == {"handoff": 1, "executable": role}  # no role, version or target cache fields


def test_pack_is_reproducible(work: Path, license_path: Path) -> None:
    first = _pack(TARGETS[0], work, license_path)
    second = work.parent / "again"
    second.mkdir()
    fleet_archive.pack(TARGETS[0], work, second, license_path)
    assert {p.name: p.read_bytes() for p in first.iterdir()} == {p.name: p.read_bytes() for p in second.iterdir()}


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("missing", "expected exactly"),
        ("extra", "expected exactly"),
        ("not executable", "not executable"),
        ("empty", "empty build output"),
    ],
)
def test_pack_refuses_damaged_build_output(work: Path, license_path: Path, damage: str, reason: str) -> None:
    if damage == "missing":
        (work / "bin/winter-hub").unlink()
    elif damage == "extra":
        (work / "stray").touch()
    elif damage == "not executable":
        (work / "bin/winter-runner").chmod(0o644)
    else:
        (work / "THIRD-PARTY-NOTICES.md").write_bytes(b"")
    out = work.parent / "out"
    out.mkdir()
    with pytest.raises(ArchiveError, match=reason):
        fleet_archive.pack(TARGETS[0], work, out, license_path)


# --- check refusals: each case rewrites one archive of a valid bundle --------------------------------------------------

_TARGET = TARGETS[0]
_HUB = f"winter-hub-{_TARGET}"


def _members(role: str = "winter-hub") -> list[Member]:
    return fleet_archive.layout(role, _TARGET, _executable(role), _LICENSE, _NOTICES)


def _raw_tar(entries: list[tuple[tarfile.TarInfo, bytes | None]]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for info, data in entries:
            if data is not None:
                info.size = len(data)
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return raw.getvalue()


def _entries(members: list[Member]) -> list[tuple[tarfile.TarInfo, bytes | None]]:
    entries: list[tuple[tarfile.TarInfo, bytes | None]] = []
    for member in members:
        info = tarfile.TarInfo(member.path)
        info.mode = member.mode
        info.type = tarfile.DIRTYPE if member.data is None else tarfile.REGTYPE
        entries.append((info, member.data))
    return entries


def _with_extra(kind: str) -> list[tuple[tarfile.TarInfo, bytes | None]]:
    entries = _entries(_members())
    info = tarfile.TarInfo(f"{_HUB}/extra")
    data: bytes | None = b"x"
    if kind == "symlink":
        info.type, info.linkname, data = tarfile.SYMTYPE, "/etc/passwd", None
    elif kind == "hardlink":
        info.type, info.linkname, data = tarfile.LNKTYPE, f"{_HUB}/LICENSE", None
    elif kind == "traversal":
        info.name = f"{_HUB}/../escape"
    elif kind == "absolute":
        info.name = "/tmp/escape"
    elif kind == "duplicate":
        info.name = f"{_HUB}/LICENSE"
    elif kind == "fifo":
        info.type, data = tarfile.FIFOTYPE, None
    elif kind == "contiguous":
        info.type = tarfile.CONTTYPE
    return [*entries, (info, data)]


def _replace(members: list[Member], path: str, *, mode: int | None = None, data: bytes | None = None) -> list[Member]:
    return [
        Member(m.path, m.mode if mode is None else mode, m.data if data is None else data) if m.path == path else m
        for m in members
    ]


def _xz(tar_bytes: bytes) -> bytes:
    return lzma.compress(tar_bytes, format=lzma.FORMAT_XZ, preset=6)


_CASES: dict[str, tuple[Callable[[], bytes], str]] = {
    "missing entry": (lambda: _xz(_raw_tar(_entries(_members()[:-1]))), "expected entries"),
    "extra entry": (lambda: _xz(_raw_tar(_with_extra("extra"))), "expected entries"),
    "symlink": (lambda: _xz(_raw_tar(_with_extra("symlink"))), "links are not allowed"),
    "hardlink": (lambda: _xz(_raw_tar(_with_extra("hardlink"))), "links are not allowed"),
    "traversal": (lambda: _xz(_raw_tar(_with_extra("traversal"))), "escapes the archive root"),
    "absolute": (lambda: _xz(_raw_tar(_with_extra("absolute"))), "escapes the archive root"),
    "duplicate": (lambda: _xz(_raw_tar(_with_extra("duplicate"))), "duplicate entries"),
    "fifo": (lambda: _xz(_raw_tar(_with_extra("fifo"))), "unsupported entry type"),
    "contiguous": (lambda: _xz(_raw_tar(_with_extra("contiguous"))), "unsupported entry type"),
    "wrong role": (lambda: _xz(_raw_tar(_entries(_members("winter-runner")))), "expected entries"),
    "lost execute": (
        lambda: _xz(_raw_tar(_entries(_replace(_members(), f"{_HUB}/winter-hub", mode=0o644)))),
        "mode 0644, expected 0755",
    ),
    "empty file": (lambda: _xz(_raw_tar(_entries(_replace(_members(), f"{_HUB}/LICENSE", data=b"")))), "empty file"),
    "cache manifest": (
        lambda: _xz(
            _raw_tar(
                _entries(
                    _replace(
                        _members(),
                        f"{_HUB}/component.toml",
                        data=b'role = "hub"\nversion = "1.2.3"\ntarget = "x"\nhandoff = 1\nexecutable = "winter-hub"\n',
                    )
                )
            )
        ),
        "manifest must be exactly",
    ),
    "corrupt stream": (lambda: _xz(_raw_tar(_entries(_members())))[:-40] + b"\0" * 40, "xz"),
    "trailing data": (lambda: _xz(_raw_tar(_entries(_members()))) + b"junk", "xz"),
    "not a tar": (lambda: _xz(b"\xff" * 1024), "corrupt tar"),
}


@pytest.mark.parametrize("case", list(_CASES))
def test_check_refuses_malformed_archive_with_a_fresh_checksum(case: str, work: Path, license_path: Path) -> None:
    out = _pack(_TARGET, work, license_path)
    make, reason = _CASES[case]
    name = f"{_HUB}.tar.xz"
    data = make()
    (out / name).write_bytes(data)
    (out / (name + ".sha256")).write_bytes(fleet_archive.checksum_line(name, data))
    with pytest.raises(ArchiveError, match=reason) as refused:
        fleet_archive.check(_TARGET, out)
    assert refused.value.subject == name


def _stale(out: Path) -> None:
    (out / f"{_HUB}.tar.xz.sha256").write_text("0" * 64 + f"  {_HUB}.tar.xz\n")


def _malformed(out: Path) -> None:
    (out / f"{_HUB}.tar.xz.sha256").write_text("not a digest\n")


def _damaged(out: Path) -> None:
    archive = out / f"{_HUB}.tar.xz"
    data = bytearray(archive.read_bytes())
    data[len(data) // 2] ^= 0xFF
    archive.write_bytes(bytes(data))


def _extra_file(out: Path) -> None:
    (out / "winter-hub.rb").write_text("formula")


def _missing_pair(out: Path) -> None:
    (out / f"winter-runner-{_TARGET}.tar.xz.sha256").unlink()


def _linked(out: Path) -> None:
    sha = out / f"{_HUB}.tar.xz.sha256"
    real = out.parent / "real.sha256"
    sha.rename(real)
    sha.symlink_to(real)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (_stale, "stale checksum"),
        (_malformed, "malformed checksum line"),
        (_damaged, "stale checksum"),
        (_extra_file, "expected exactly"),
        (_missing_pair, "expected exactly"),
        (_linked, "not a regular file"),
    ],
)
def test_check_refuses_a_damaged_bundle(
    work: Path, license_path: Path, damage: Callable[[Path], None], reason: str
) -> None:
    out = _pack(_TARGET, work, license_path)
    damage(out)
    with pytest.raises(ArchiveError, match=reason):
        fleet_archive.check(_TARGET, out)


def test_check_refuses_a_bundle_for_another_target(work: Path, license_path: Path) -> None:
    out = _pack(TARGETS[0], work, license_path)
    with pytest.raises(ArchiveError, match="expected exactly"):
        fleet_archive.check(TARGETS[1], out)


@pytest.mark.parametrize(
    ("limit", "reason"),
    [
        ("ARCHIVE_LIMIT", "archive exceeds"),
        ("EXTRACTED_LIMIT", "decoded tar exceeds"),
        ("DECODER_MEMORY_LIMIT", "corrupt xz stream"),
    ],
)
def test_check_enforces_the_installer_bounds(
    work: Path, license_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, reason: str
) -> None:
    out = _pack(_TARGET, work, license_path)
    monkeypatch.setattr(fleet_archive, limit, 64)
    with pytest.raises(ArchiveError, match=reason):
        fleet_archive.check(_TARGET, out)


# --- command line ------------------------------------------------------------------------------------------------------


def _run(*args: str | Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo_root() / "scripts/fleet_release.py"), *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
    )


def test_command_line_packs_checks_and_reports_failures(work: Path, tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "LICENSE").write_bytes(_LICENSE)
    out = tmp_path / "out"

    packed = _run("pack", "1.2.3", _TARGET, work, out, cwd=checkout)
    assert packed.returncode == 0, packed.stderr
    assert _run("check", _TARGET, out, cwd=checkout).returncode == 0

    _stale(out)
    failed = _run("check", _TARGET, out, cwd=checkout)
    assert failed.returncode == 1
    assert failed.stderr == f"check {_TARGET} {_HUB}.tar.xz.sha256: stale checksum\n"

    assert _run("check", _TARGET, cwd=checkout).returncode == 2
    inside = _run("pack", "1.2.3", _TARGET, work, checkout / "out", cwd=checkout)
    assert inside.returncode == 1 and "outside the checkout" in inside.stderr
    nested = _run("pack", "1.2.3", _TARGET, work, work / "out", cwd=checkout)
    assert nested.returncode == 1 and "disjoint" in nested.stderr
    bad = _run("pack", "v1.2.3", _TARGET, work, tmp_path / "other", cwd=checkout)
    assert bad.returncode == 1 and "invalid Fleet version" in bad.stderr


# --- collect -----------------------------------------------------------------------------------------------------------

_RUN_ID, _COMMIT, _VERSION = "4711", "c0" * 20, "1.2.3-rc.2"


@pytest.fixture
def incoming(work: Path, license_path: Path, tmp_path: Path) -> Path:
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    for target in TARGETS:
        directory = incoming / fleet_archive.staged_name(_RUN_ID, _COMMIT, _VERSION, target)
        _pack(target, work, license_path).rename(directory)
    return incoming


def _staged(incoming: Path, target: str) -> Path:
    return incoming / f"fleet-clients-{_RUN_ID}-{_COMMIT}-{_VERSION}-{target}"


def _collect(incoming: Path, dest: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    cwd.mkdir(exist_ok=True)
    return _run("collect", _RUN_ID, _VERSION, _COMMIT, incoming, dest, cwd=cwd)


def test_collect_copies_all_sixteen_files_unchanged(incoming: Path, tmp_path: Path) -> None:
    dest = tmp_path / "runner-temp" / "checked"

    collected = _collect(incoming, dest, tmp_path / "checkout")

    assert collected.returncode == 0, collected.stderr
    sources = {path.name: path.read_bytes() for path in incoming.glob("*/*")}
    assert len(sources) == 16
    assert {path.name: path.read_bytes() for path in dest.iterdir()} == sources
    assert list(dest.parent.iterdir()) == [dest]


def _renamed(old: str, new: str) -> Callable[[Path], object]:
    def damage(incoming: Path) -> None:
        directory = _staged(incoming, TARGETS[-1])
        directory.rename(incoming / directory.name.replace(old, new))

    return damage


def _duplicated(incoming: Path) -> None:
    source = _staged(incoming, TARGETS[-1])
    shutil.copytree(source, incoming / source.name.replace(_RUN_ID, "4712"))


def _swapped(incoming: Path) -> None:
    first, last = _staged(incoming, TARGETS[0]), _staged(incoming, TARGETS[-1])
    spare = incoming.parent / "spare"
    first.rename(spare)
    last.rename(first)
    spare.rename(last)


def _collided(incoming: Path) -> None:
    for path in _staged(incoming, TARGETS[0]).iterdir():
        shutil.copy(path, _staged(incoming, TARGETS[-1]) / path.name)


def _linked_directory(incoming: Path) -> None:
    directory = _staged(incoming, TARGETS[-1])
    real = incoming.parent / "real"
    directory.rename(real)
    directory.symlink_to(real)


def _missing_bundle(incoming: Path) -> None:
    shutil.rmtree(_staged(incoming, TARGETS[-1]))


def _stray_incoming(incoming: Path) -> None:
    (incoming / "stray").touch()


def _in_last(damage: Callable[[Path], None]) -> Callable[[Path], None]:
    """Damage the last target's bundle, so every earlier bundle has already passed its check."""

    def apply(incoming: Path) -> None:
        damage(_staged(incoming, TARGETS[-1]))

    return apply


def _corrupt(directory: Path) -> None:
    name = f"winter-hub-{TARGETS[-1]}.tar.xz"
    (directory / name).write_bytes(b"not xz")
    (directory / (name + ".sha256")).write_bytes(fleet_archive.checksum_line(name, b"not xz"))


@pytest.mark.parametrize(
    "damage",
    [
        _renamed(_RUN_ID, "4712"),
        _renamed(_COMMIT, "d1" * 20),
        _renamed(_VERSION, "1.2.3"),
        _renamed(TARGETS[-1], "riscv64gc-unknown-linux-musl"),
        _duplicated,
        _swapped,
        _collided,
        _linked_directory,
        _missing_bundle,
        _stray_incoming,
        _in_last(lambda directory: (directory / "stray").touch()),
        _in_last(lambda directory: (directory / f"winter-runner-{TARGETS[-1]}.tar.xz").unlink()),
        _in_last(_corrupt),
    ],
    ids=[
        "other run",
        "other commit",
        "other version",
        "other target",
        "duplicate bundle",
        "swapped targets",
        "colliding files",
        "linked directory",
        "missing bundle",
        "extra incoming file",
        "extra bundle file",
        "incomplete bundle",
        "corrupt bundle",
    ],
)
def test_collect_leaves_nothing_behind_when_refusing(
    incoming: Path, tmp_path: Path, damage: Callable[[Path], object]
) -> None:
    damage(incoming)
    dest = tmp_path / "runner-temp" / "checked"

    refused = _collect(incoming, dest, tmp_path / "checkout")

    assert refused.returncode == 1, refused.stderr
    assert refused.stderr.startswith("collect ")
    assert not dest.parent.exists()


def test_collect_names_the_refused_target_and_file(incoming: Path, tmp_path: Path) -> None:
    _corrupt(_staged(incoming, TARGETS[-1]))
    refused = _collect(incoming, tmp_path / "checked", tmp_path / "checkout")
    assert refused.stderr.startswith(
        f"collect {TARGETS[-1]} winter-hub-{TARGETS[-1]}.tar.xz: truncated or trailing xz data\n"
    )


def test_collect_leaves_nothing_behind_when_a_copy_fails(
    incoming: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies: list[object] = []

    def fail_late(source: Path, target: Path) -> None:
        if len(copies) == 9:
            raise OSError("disk full")
        copies.append(target.write_bytes(source.read_bytes()))

    monkeypatch.setattr(fleet_archive.shutil, "copyfile", fail_late)
    dest = tmp_path / "runner-temp" / "checked"
    with pytest.raises(OSError, match="disk full"):
        fleet_archive.collect(_RUN_ID, _VERSION, _COMMIT, incoming, dest)
    assert list(dest.parent.iterdir()) == []


def test_collect_refuses_bad_arguments(incoming: Path, tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    dest = tmp_path / "checked"
    for arguments, reason in (
        (("0", _VERSION, _COMMIT, incoming, dest), "invalid run ID"),
        ((_RUN_ID, "v1.2.3", _COMMIT, incoming, dest), "invalid Fleet version"),
        ((_RUN_ID, _VERSION, "c0ffee", incoming, dest), "invalid commit"),
        ((_RUN_ID, _VERSION, _COMMIT, incoming, checkout / "checked"), "outside the checkout"),
        ((_RUN_ID, _VERSION, _COMMIT, incoming, incoming / "checked"), "disjoint"),
    ):
        refused = _run("collect", *arguments, cwd=checkout)
        assert refused.returncode == 1 and reason in refused.stderr, refused.stderr
    assert not dest.exists()

    dest.mkdir()
    occupied = _collect(incoming, dest, checkout)
    assert occupied.returncode == 1 and "destination must not exist" in occupied.stderr
    assert list(dest.iterdir()) == []
