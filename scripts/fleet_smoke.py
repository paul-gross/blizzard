"""Extract checked Fleet client archives, inspect them natively, and run each role with a clean home."""

import os
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

from fleet_archive import ROLES, ArchiveError, archive_name, check

# Multi-architecture index digests; Docker resolves the variant matching the native runner.
IMAGES = (
    "docker.io/library/alpine:3@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e",
    "docker.io/library/debian:oldstable-slim@sha256:9edc463cb71d29a0ca408fa1959c4123379438970d62f4760fa19da805b14933",
)
ELF_MACHINES = {"x86_64": "Advanced Micro Devices X86-64", "aarch64": "AArch64"}
MACHO_ARCHES = {"x86_64": "x86_64", "aarch64": "arm64"}
MINIMUM_MACOS = "15.0"
_PATH = "/usr/bin:/bin"


def _tool(role: str, argv: Sequence[str], check_name: str) -> str:
    result = subprocess.run(argv, capture_output=True, text=True)
    if result.returncode:
        raise ArchiveError(role, f"{check_name}: {argv[0]} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def _extract(target: str, out: Path, dest: Path) -> dict[str, Path]:
    for members in check(target, out).values():
        for member in members:
            path = dest / member.path
            if member.data is None:
                path.mkdir()
            else:
                path.write_bytes(member.data)
            path.chmod(member.mode)
    return {role: dest / archive_name(role, target).removesuffix(".tar.xz") / role for role in ROLES}


def _inspect_linux(role: str, binary: Path, arch: str) -> None:
    report = _tool(role, ["readelf", "--file-header", "--program-headers", "--dynamic", "--wide", str(binary)], "elf")
    machines = [line.split(":", 1)[1].strip() for line in report.splitlines() if line.strip().startswith("Machine:")]
    if machines != [ELF_MACHINES[arch]]:
        raise ArchiveError(role, f"elf: machine {machines}, expected {ELF_MACHINES[arch]!r}")
    if any(line.split()[:1] == ["INTERP"] for line in report.splitlines()):
        raise ArchiveError(role, "linkage: dynamic executable has an INTERP program header")
    if "(NEEDED)" in report:
        raise ArchiveError(role, "linkage: dynamic executable has NEEDED entries")


def _inspect_macos(role: str, binary: Path, arch: str) -> None:
    arches = _tool(role, ["lipo", "-archs", str(binary)], "mach-o").split()
    if arches != [MACHO_ARCHES[arch]]:
        raise ArchiveError(role, f"mach-o: architectures {arches}, expected [{MACHO_ARCHES[arch]!r}]")
    build = _tool(role, ["vtool", "-show-build", str(binary)], "minimum").split()
    minimums = [build[index + 1] for index, word in enumerate(build[:-1]) if word == "minos"]
    if minimums != [MINIMUM_MACOS]:
        raise ArchiveError(role, f"minimum: macOS {minimums}, expected {MINIMUM_MACOS}")
    _tool(role, ["codesign", "--verify", "--strict", str(binary)], "signature")


def _probe(role: str, version: str, where: str, prefix: Sequence[str], cwd: Path, env: dict[str, str]) -> None:
    """`E --help` names the role; `E --version` prints exactly `E V`."""
    for flag in ("--help", "--version"):
        result = subprocess.run([*prefix, flag], cwd=cwd, env=env, capture_output=True)
        if result.returncode:
            raise ArchiveError(
                role, f"{where} {flag}: exited {result.returncode}: {result.stderr.decode(errors='replace').strip()}"
            )
        stdout = result.stdout.decode(errors="replace")
        if flag == "--help" and not any(line.startswith(f"Usage: {role} ") for line in stdout.splitlines()):
            raise ArchiveError(role, f"{where} --help: does not identify {role}: {stdout[:80]!r}")
        if flag == "--version" and stdout != f"{role} {version}\n":
            raise ArchiveError(role, f"{where} --version: expected {role} {version}, got {stdout!r}")


def _clean_env(home: Path) -> dict[str, str]:
    """A fresh home and no inherited service settings."""
    return {
        "PATH": _PATH,
        "HOME": str(home),
        **{
            name: str(home / sub)
            for name, sub in (
                ("XDG_CONFIG_HOME", ".config"),
                ("XDG_DATA_HOME", ".local/share"),
                ("XDG_STATE_HOME", ".local/state"),
                ("XDG_CACHE_HOME", ".cache"),
            )
        },
    }


def smoke(version: str, target: str, out: Path) -> None:
    """Check `out`, extract it to a private temporary tree, inspect each executable and run its probes."""
    arch = target.split("-", 1)[0]
    with tempfile.TemporaryDirectory(prefix="fleet-smoke-") as scratch:
        base = Path(scratch)
        extracted = base / "extracted"
        extracted.mkdir()
        binaries = _extract(target, out, extracted)
        for role, binary in binaries.items():
            if target.endswith("-musl"):
                _inspect_linux(role, binary, arch)
            else:
                _inspect_macos(role, binary, arch)
            run, home = base / f"run-{role}", base / f"home-{role}"
            run.mkdir()
            home.mkdir()
            _probe(role, version, "native", [str(binary)], run, _clean_env(home))
            if target.endswith("-musl"):
                for image in IMAGES:
                    container = [
                        "docker", "run", "--rm", "--network", "none", "--pull", "missing",
                        "--volume", f"{binary.parent}:/smoke:ro",
                        "--tmpfs", "/probe", "--workdir", "/probe", "--env", "HOME=/probe",
                        image, f"/smoke/{role}",
                    ]  # fmt: skip
                    _probe(role, version, f"container {image.split('@')[0]}", container, run, dict(os.environ))
