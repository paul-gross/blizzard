"""Pack, check and collect the per-role Fleet client archives without executing their contents."""

import hashlib
import io
import lzma
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROLES = ("winter-hub", "winter-runner")
BOTH_ROLES = "/".join(ROLES)
TARGETS = (
    "x86_64-unknown-linux-musl",
    "aarch64-unknown-linux-musl",
    "x86_64-apple-darwin",
    "aarch64-apple-darwin",
)
NOTICES = "THIRD-PARTY-NOTICES.md"
# engineering:platform/component-install/archive-confinement — the launcher's own Limits::DEFAULT.
ARCHIVE_LIMIT = 512 << 20
EXTRACTED_LIMIT = 1 << 30
DECODER_MEMORY_LIMIT = 256 << 20
_CHUNK = 1 << 20
_DIGEST = re.compile(r"[0-9a-f]{64}")


class ArchiveError(Exception):
    """A Fleet release script's refusal, naming the file, role or evidence it concerns."""

    target: str | None = None  # set where one stage covers several targets

    def __init__(self, subject: str, reason: str) -> None:
        super().__init__(reason)
        self.subject = subject


@dataclass(frozen=True)
class Member:
    """One archive entry's checked shape."""

    path: str
    mode: int
    data: bytes | None  # None for the directory


def archive_name(role: str, target: str) -> str:
    return f"{role}-{target}.tar.xz"


def manifest(role: str) -> bytes:
    """The launcher's static declaration — never the installed five-field manifest."""
    return f'handoff = 1\nexecutable = "{role}"\n'.encode()


def bundle(target: str) -> set[str]:
    names = {archive_name(role, target) for role in ROLES}
    return names | {name + ".sha256" for name in names}


def checksum_line(name: str, data: bytes) -> bytes:
    return f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()


def layout(role: str, target: str, executable: bytes, license_text: bytes, notices: bytes) -> list[Member]:
    root = f"{role}-{target}"
    return [
        Member(root, 0o755, None),
        Member(f"{root}/{role}", 0o755, executable),
        Member(f"{root}/LICENSE", 0o644, license_text),
        Member(f"{root}/{NOTICES}", 0o644, notices),
        Member(f"{root}/component.toml", 0o644, manifest(role)),
    ]


def encode(members: list[Member]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for member in members:
            info = tarfile.TarInfo(member.path)
            info.mode = member.mode
            info.mtime = 0
            info.uname = info.gname = ""
            if member.data is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(member.data)
                tar.addfile(info, io.BytesIO(member.data))
    return lzma.compress(raw.getvalue(), format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC64, preset=6)


def _input(path: Path, executable: bool) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ArchiveError(path.name, "missing or not a regular file")
    if executable and not path.stat().st_mode & 0o100:
        raise ArchiveError(path.name, "build output is not executable")
    data = path.read_bytes()
    if not data:
        raise ArchiveError(path.name, "empty build output")
    return data


def pack(target: str, work: Path, out: Path, license_path: Path) -> None:
    """Write bundle(target) into the empty `out` from `build`'s outputs in `work`, then check it."""
    if target not in TARGETS:
        raise ArchiveError(target, "unknown target")
    expected = {Path("bin"), *(Path("bin") / role for role in ROLES), Path(NOTICES)}
    present = {path.relative_to(work) for path in work.rglob("*")}
    if present != expected:
        raise ArchiveError(
            str(work), f"expected exactly {sorted(map(str, expected))}, found {sorted(map(str, present))}"
        )
    if any(out.iterdir()):
        raise ArchiveError(str(out), "output directory must be empty")
    license_text = _input(license_path, executable=False)
    notices = _input(work / NOTICES, executable=False)
    staged: dict[str, list[Member]] = {}
    for role in ROLES:
        members = layout(role, target, _input(work / "bin" / role, executable=True), license_text, notices)
        name = archive_name(role, target)
        data = encode(members)
        (out / name).write_bytes(data)
        (out / (name + ".sha256")).write_bytes(checksum_line(name, data))
        staged[name] = members
    for name, members in check(target, out).items():
        if members != staged[name]:
            raise ArchiveError(name, "packed archive differs from the build inputs")


def _bounded_decode(name: str, data: bytes) -> bytes:
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=DECODER_MEMORY_LIMIT)
    out = bytearray()
    try:
        chunk = decoder.decompress(data, max_length=_CHUNK)
        while True:
            out += chunk
            if len(out) > EXTRACTED_LIMIT:
                raise ArchiveError(name, f"decoded tar exceeds {EXTRACTED_LIMIT} bytes")
            if decoder.eof or (decoder.needs_input and not chunk):
                break
            chunk = decoder.decompress(b"", max_length=_CHUNK)
    except lzma.LZMAError as error:
        raise ArchiveError(name, f"corrupt xz stream: {error}") from error
    if not decoder.eof or decoder.unused_data:
        raise ArchiveError(name, "truncated or trailing xz data")
    return bytes(out)


def _read_members(name: str, tar_bytes: bytes) -> list[Member]:
    members: list[Member] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
            for info in tar:
                path = info.name.rstrip("/") if info.isdir() else info.name
                if path.startswith("/") or ".." in path.split("/"):
                    raise ArchiveError(name, f"{info.name!r}: path escapes the archive root")
                if info.issym() or info.islnk():
                    raise ArchiveError(name, f"{info.name!r}: links are not allowed")
                if info.isdir():
                    members.append(Member(path, info.mode, None))
                elif info.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
                    extracted = tar.extractfile(info)
                    assert extracted is not None
                    members.append(Member(path, info.mode, extracted.read()))
                else:
                    raise ArchiveError(name, f"{info.name!r}: unsupported entry type")
    except tarfile.TarError as error:
        raise ArchiveError(name, f"corrupt tar: {error}") from error
    return members


def _check_layout(name: str, role: str, target: str, members: list[Member]) -> None:
    paths = [member.path for member in members]
    duplicates = sorted({path for path in paths if paths.count(path) > 1})
    if duplicates:
        raise ArchiveError(name, f"duplicate entries {duplicates}")
    want = {member.path: member for member in layout(role, target, b"", b"", b"")}
    if set(paths) != set(want):
        raise ArchiveError(name, f"expected entries {sorted(want)}, found {sorted(paths)}")
    for member in members:
        expected = want[member.path]
        if (member.data is None) != (expected.data is None):
            raise ArchiveError(name, f"{member.path}: wrong entry type")
        if member.mode != expected.mode:
            raise ArchiveError(name, f"{member.path}: mode {member.mode:04o}, expected {expected.mode:04o}")
        if member.data is not None and not member.data:
            raise ArchiveError(name, f"{member.path}: empty file")
        if member.path.endswith("/component.toml") and member.data != manifest(role):
            raise ArchiveError(name, f"{member.path}: manifest must be exactly {manifest(role)!r}")


def check(target: str, out: Path) -> dict[str, list[Member]]:
    """Validate the exact bundle and both archive layouts in memory; never extract to disk or execute."""
    if target not in TARGETS:
        raise ArchiveError(target, "unknown target")
    entries = {path.name: path for path in out.iterdir()}
    if set(entries) != bundle(target):
        raise ArchiveError(str(out), f"expected exactly {sorted(bundle(target))}, found {sorted(entries)}")
    for path in entries.values():
        if path.is_symlink() or not path.is_file():
            raise ArchiveError(path.name, "not a regular file")
    checked: dict[str, list[Member]] = {}
    for role in ROLES:
        name = archive_name(role, target)
        if entries[name].stat().st_size > ARCHIVE_LIMIT:
            raise ArchiveError(name, f"archive exceeds {ARCHIVE_LIMIT} bytes")
        data = entries[name].read_bytes()
        line = entries[name + ".sha256"].read_bytes()
        digest, _, rest = line.decode(errors="replace").partition("  ")
        if not _DIGEST.fullmatch(digest) or rest != name + "\n":
            raise ArchiveError(name + ".sha256", "malformed checksum line")
        if line != checksum_line(name, data):
            raise ArchiveError(name + ".sha256", "stale checksum")
        members = _read_members(name, _bounded_decode(name, data))
        _check_layout(name, role, target, members)
        checked[name] = members
    return checked


def staged_name(run_id: str, commit: str, version: str, target: str) -> str:
    """The Actions artifact, and so the incoming directory, holding one run's bundle(target)."""
    return f"fleet-clients-{run_id}-{commit}-{version}-{target}"


def collect(run_id: str, version: str, commit: str, incoming: Path, dest: Path) -> None:
    """Check every target's bundle under `incoming`, then create `dest` holding all their pairs, or nothing."""
    if dest.exists():
        raise ArchiveError(str(dest), "destination must not exist")
    directories = {staged_name(run_id, commit, version, target): target for target in TARGETS}
    present = {path.name: path for path in incoming.iterdir()}
    if set(present) != set(directories):
        raise ArchiveError(str(incoming), f"expected exactly {sorted(directories)}, found {sorted(present)}")
    for name, target in directories.items():
        try:
            if present[name].is_symlink() or not present[name].is_dir():
                raise ArchiveError(name, "not a directory")
            check(target, present[name])
        except ArchiveError as error:
            error.target = target
            raise
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        staged = Path(scratch) / "checked"
        staged.mkdir()
        for name, target in directories.items():
            for file in bundle(target):
                shutil.copyfile(present[name] / file, staged / file)
        staged.rename(dest)
