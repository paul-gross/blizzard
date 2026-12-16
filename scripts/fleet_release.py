#!/usr/bin/env python3
"""Prepare tagged Fleet binaries from the checkout, independently of development staging."""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import fleet_notices
import fleet_workspace

PROMPT = Path("src/blizzard/runner/harness/prompts/samples/winter/workspace-prompt.md")
ROLES = ("winter-hub", "winter-runner")
NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}(?:-rc\.[1-9][0-9]*)?")


def native_target() -> str:
    system, machine = platform.system(), platform.machine()
    arch = "aarch64" if machine == "arm64" else machine
    if system not in {"Linux", "Darwin"} or arch not in {"x86_64", "aarch64"}:
        raise ValueError(f"unsupported build host {system} {machine}")
    return f"{arch}-unknown-linux-musl" if system == "Linux" else f"{arch}-apple-darwin"


def copy_inputs(root: Path, tree: Path) -> None:
    (tree / PROMPT).parent.mkdir(parents=True)
    for path in (Path("Cargo.toml"), Path("Cargo.lock"), Path("rust-toolchain.toml"), PROMPT):
        shutil.copyfile(root / path, tree / path)
    for directory in ("projects", "openapi"):
        shutil.copytree(root / directory, tree / directory, symlinks=True)


def build(version: str, target: str, work: Path) -> None:
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid Fleet version: {version!r}")
    host = native_target()
    if target != host:
        raise ValueError(f"expected native target {host}")
    root = Path.cwd()
    if not work.is_absolute() or work.resolve().is_relative_to(root):
        raise ValueError("work must be an absolute path outside the checkout")
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise ValueError(f"{work} must be empty")

    with tempfile.TemporaryDirectory(dir=work) as scratch:
        base = Path(scratch)
        tree, artifacts = base / "source", base / "target"
        copy_inputs(root, tree)
        env = dict(os.environ, CARGO_TARGET_DIR=str(artifacts))
        if target.endswith("-musl"):
            key = target.replace("-", "_")
            env[f"CC_{key}"] = "musl-gcc"
            env[f"CARGO_TARGET_{key.upper()}_LINKER"] = "musl-gcc"
            # musl-gcc specs can discard Rust's static PIE link flags, breaking startup.
            env["CARGO_ENCODED_RUSTFLAGS"] = "-Crelocation-model=static"
        else:
            env["MACOSX_DEPLOYMENT_TARGET"] = "15.0"
        fleet_workspace.stamp(tree, version, env)
        subprocess.run(
            ["cargo", "build", "--release", "--frozen", "--target", target, "-p", ROLES[0], "-p", ROLES[1]],
            cwd=tree,
            env=env,
            check=True,
        )
        notices = base / "THIRD-PARTY-NOTICES.md"
        fleet_notices.generate(root, tree, env, notices)
        binaries = base / "bin"
        binaries.mkdir()
        for role in ROLES:
            source = artifacts / target / "release" / role
            if (
                source.is_symlink()
                or not source.is_file()
                or not source.stat().st_size
                or not os.access(source, os.X_OK)
            ):
                raise ValueError(f"{role}: missing or invalid release executable")
            binary = binaries / role
            shutil.copy(source, binary)
            if target.endswith("-darwin"):
                subprocess.run(["codesign", "--force", "--sign", "-", str(binary)], check=True)
            reported = subprocess.check_output([binary, "--version"], cwd=base)
            if reported != f"{role} {version}\n".encode():
                raise ValueError(f"{role}: expected version {version}, got {reported!r}")
        notices.rename(work / notices.name)
        binaries.rename(work / "bin")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("build")
    command.add_argument("version")
    command.add_argument("target")
    command.add_argument("work", type=Path)
    args = parser.parse_args()
    try:
        build(args.version, args.target, args.work)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"build {args.target} winter-hub/winter-runner: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
