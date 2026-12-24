"""Smoke extracted Fleet client archives with fixture executables and native tool doubles."""

import importlib
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.support.repo_files import repo_root

_VERSION = "1.2.3-rc.1"
_ARCH = platform.machine().replace("arm64", "aarch64")
_LINUX = f"{_ARCH}-unknown-linux-musl"
_DARWIN = f"{_ARCH}-apple-darwin"
_OTHER = "aarch64" if _ARCH == "x86_64" else "x86_64"

# Fails unless it runs from an empty directory with an empty home and no inherited service settings.
_EXECUTABLE = """\
#!/bin/sh
[ -z "$(ls -A .)" ] && [ -z "$(ls -A "$HOME")" ] && [ -z "$BLIZZARD_HUB_URL" ] || exit 7
case "$1" in
  --help) printf 'Steer it\n\nUsage: HELP_ROLE [OPTIONS] <COMMAND>\n'; exit HELP_EXIT ;;
  --version) echo "ROLE REPORTED" ;;
  *) exit 2 ;;
esac
"""

_DOUBLES = {
    "readelf": """\
import os, sys
assert {"--file-header", "--program-headers", "--dynamic"} <= set(sys.argv)
assert open(sys.argv[-1]).read().startswith("#!/bin/sh")
machine = {"x86_64": "Advanced Micro Devices X86-64", "aarch64": "AArch64"}[os.environ["ELF_ARCH"]]
print("ELF Header:\\n  Class: ELF64\\n  Machine:                           " + machine)
print("Program Headers:\\n  LOAD 0x0 0x0")
if os.getenv("ELF_INTERP"):
    print("  INTERP 0x0 0x0\\n      [Requesting program interpreter: /lib/ld-musl.so.1]")
if os.getenv("ELF_NEEDED"):
    print("Dynamic section:\\n 0x0000000000000001 (NEEDED) Shared library: [libc.so]")
else:
    print("There is no dynamic section in this file.")
""",
    "lipo": """\
import os, sys
assert sys.argv[1] == "-archs"
print(os.environ["MACHO_ARCH"])
""",
    "vtool": """\
import os, sys
assert sys.argv[1] == "-show-build"
print("Load command 9\\n      cmd LC_BUILD_VERSION\\n platform MACOS\\n    minos " + os.getenv("MINOS", "15.0") + "\\n      sdk 15.2")
""",
    "codesign": """\
import os, sys
assert sys.argv[1:3] == ["--verify", "--strict"]
sys.exit("invalid signature" if os.getenv("UNSIGNED") else 0)
""",
    "docker": """\
import os, subprocess, sys, tempfile
args = sys.argv[1:]
with open(os.environ["DOCKER_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
assert args[:2] == ["run", "--rm"] and args[args.index("--network") + 1] == "none"
if os.getenv("CONTAINER_FAIL") and args[-3].startswith(os.environ["CONTAINER_FAIL"]):
    sys.exit(125)
source = args[args.index("--volume") + 1].split(":")[0]
role = args[-2].removeprefix("/smoke/")
with tempfile.TemporaryDirectory() as probe:
    result = subprocess.run([os.path.join(source, role), args[-1]], cwd=probe, env={"PATH": "/usr/bin:/bin", "HOME": probe})
sys.exit(result.returncode)
""",
}


def _executable(role: str, *, help_role: str | None = None, reported: str = _VERSION, help_exit: int = 0) -> bytes:
    text = _EXECUTABLE.replace("HELP_ROLE", help_role or role).replace("HELP_EXIT", str(help_exit))
    return text.replace("ROLE", role).replace("REPORTED", reported).encode()


@pytest.fixture
def smoke(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, script in _DOUBLES.items():
        (tools / name).write_text(f"#!{sys.executable}\n{script}")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ELF_ARCH", _ARCH)
    monkeypatch.setenv("MACHO_ARCH", "arm64" if _ARCH == "aarch64" else "x86_64")
    monkeypatch.setenv("DOCKER_LOG", str(tmp_path / "docker.log"))
    monkeypatch.setenv("BLIZZARD_HUB_URL", "http://service.invalid")
    monkeypatch.syspath_prepend(str(repo_root() / "scripts"))  # pyright: ignore[reportUnknownMemberType] -- pytest's untyped path parameter
    # The release script imports its siblings as top-level modules; share that one `fleet_archive`.
    return importlib.import_module("fleet_smoke")


def _bundle(tmp_path: Path, target: str, runner: bytes | None = None) -> Path:
    fleet_archive: Any = importlib.import_module("fleet_archive")

    work, out = tmp_path / f"work-{target}", tmp_path / f"out-{target}"
    (work / "bin").mkdir(parents=True)
    out.mkdir()
    for role in fleet_archive.ROLES:
        binary = work / "bin" / role
        binary.write_bytes(runner if runner and role == "winter-runner" else _executable(role))
        binary.chmod(0o755)
    (work / "THIRD-PARTY-NOTICES.md").write_text("notices\n")
    (tmp_path / "LICENSE").write_text("license\n")
    fleet_archive.pack(target, work, out, tmp_path / "LICENSE")
    return out


@pytest.mark.parametrize("target", [_LINUX, _DARWIN])
def test_extracted_roles_pass_native_inspection_and_probes(smoke: Any, tmp_path: Path, target: str) -> None:
    smoke.smoke(_VERSION, target, _bundle(tmp_path, target))
    log = tmp_path / "docker.log"
    if target == _LINUX:
        calls = log.read_text().splitlines()
        assert len(calls) == 2 * 2 * 2  # roles x images x probes
        for image in smoke.IMAGES:
            assert "@sha256:" in image
            assert sum(image in call for call in calls) == 4
    else:
        assert not log.exists()


@pytest.mark.parametrize(
    ("target", "env", "reason"),
    [
        (_LINUX, {"ELF_ARCH": _OTHER}, "elf: machine"),
        (_LINUX, {"ELF_INTERP": "1"}, "INTERP"),
        (_LINUX, {"ELF_NEEDED": "1"}, "NEEDED"),
        (
            _LINUX,
            {"CONTAINER_FAIL": "docker.io/library/debian"},
            "container docker.io/library/debian:oldstable-slim --help: exited 125",
        ),
        (_DARWIN, {"MACHO_ARCH": "arm64 x86_64"}, "mach-o: architectures"),
        (_DARWIN, {"MINOS": "14.0"}, "minimum: macOS"),
        (_DARWIN, {"UNSIGNED": "1"}, "signature: codesign"),
    ],
)
def test_native_inspection_refuses(
    smoke: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, env: dict[str, str], reason: str
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(smoke.ArchiveError, match=reason):
        smoke.smoke(_VERSION, target, _bundle(tmp_path, target))


@pytest.mark.parametrize(
    ("runner", "reason"),
    [
        (_executable("winter-runner", help_exit=3), "native --help: exited 3"),
        (_executable("winter-runner", help_role="winter-hub"), "does not identify winter-runner"),
        (
            _executable("winter-runner", reported="1.2.3"),
            "expected winter-runner 1.2.3-rc.1, got 'winter-runner 1.2.3\\\\n'",
        ),
    ],
)
def test_probe_runs_the_extracted_role_and_refuses(smoke: Any, tmp_path: Path, runner: bytes, reason: str) -> None:
    out = _bundle(tmp_path, _LINUX, runner)
    with pytest.raises(smoke.ArchiveError, match=reason) as error:
        smoke.smoke(_VERSION, _LINUX, out)
    assert error.value.subject == "winter-runner"


def test_smoke_refuses_an_unchecked_bundle(smoke: Any, tmp_path: Path) -> None:
    out = _bundle(tmp_path, _LINUX)
    (out / f"winter-hub-{_LINUX}.tar.xz").write_bytes(b"tampered")
    with pytest.raises(smoke.ArchiveError, match="stale checksum"):
        smoke.smoke(_VERSION, _LINUX, out)


def _run(*args: str | Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo_root() / "scripts/fleet_release.py"), *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
    )


def test_command_line_smokes_the_native_target(smoke: Any, tmp_path: Path) -> None:
    native = _DARWIN if sys.platform == "darwin" else _LINUX
    foreign = f"{_OTHER}-{native.split('-', 1)[1]}"
    out = _bundle(tmp_path, native)
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    passed = _run("smoke", _VERSION, native, out, cwd=checkout)
    assert passed.returncode == 0, passed.stderr
    stale = _run("smoke", "1.2.3", native, out, cwd=checkout)
    assert stale.returncode == 1 and stale.stderr.startswith(f"smoke {native} winter-hub: ")
    assert "expected native target" in _run("smoke", "1.2.3", foreign, out, cwd=checkout).stderr
    assert "invalid Fleet version" in _run("smoke", "v1.2.3", native, out, cwd=checkout).stderr
    assert "outside the checkout" in _run("smoke", "1.2.3", native, checkout, cwd=checkout).stderr
