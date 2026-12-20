#!/usr/bin/env python3
"""Package tagged Fleet clients, independently of development staging, and prove their installation.

Builds, packs, checks, smokes and collects the client archives, verifies the Winter launcher pins and installs the
clients through that launcher.
"""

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

import fleet_archive
import fleet_formula
import fleet_install
import fleet_launcher
import fleet_notices
import fleet_smoke
import fleet_workspace

PROMPT = Path("src/winter_fleet/runner/harness/prompts/samples/winter/workspace-prompt.md")
ROLES = ("winter-hub", "winter-runner")
NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}(?:-rc\.[1-9][0-9]*)?")
RUN_ID = re.compile(r"[1-9][0-9]*")
COMMIT = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9._-]*")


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


def outside_checkout(name: str, path: Path) -> Path:
    if not path.is_absolute() or path.resolve().is_relative_to(Path.cwd()):
        raise ValueError(f"{name} must be an absolute path outside the checkout")
    return path.resolve()


def build(version: str, target: str, work: Path) -> None:
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid Fleet version: {version!r}")
    host = native_target()
    if target != host:
        raise ValueError(f"expected native target {host}")
    root = Path.cwd()
    work = outside_checkout("work", work)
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


def pack(version: str, target: str, work: Path, out: Path) -> None:
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid Fleet version: {version!r}")
    work, out = outside_checkout("work", work), outside_checkout("out", out)
    if work.is_relative_to(out) or out.is_relative_to(work):
        raise ValueError("work and out must be disjoint")
    out.mkdir(parents=True, exist_ok=True)
    fleet_archive.pack(target, work, out, Path.cwd() / "LICENSE")


def check(target: str, out: Path) -> None:
    fleet_archive.check(target, outside_checkout("out", out))


def smoke(version: str, target: str, out: Path) -> None:
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid Fleet version: {version!r}")
    host = native_target()
    if target != host:
        raise ValueError(f"expected native target {host}")
    fleet_smoke.smoke(version, target, outside_checkout("out", out))


def collect(run_id: str, version: str, commit: str, incoming: Path, dest: Path) -> None:
    if not RUN_ID.fullmatch(run_id):
        raise ValueError(f"invalid run ID: {run_id!r}")
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid Fleet version: {version!r}")
    if not COMMIT.fullmatch(commit):
        raise ValueError(f"invalid commit: {commit!r}")
    incoming, dest = outside_checkout("incoming", incoming), outside_checkout("dest", dest)
    if incoming.is_relative_to(dest) or dest.is_relative_to(incoming):
        raise ValueError("incoming and dest must be disjoint")
    fleet_archive.collect(run_id, version, commit, incoming, dest)


def formula(repository: str, version: str, target: str, out: Path) -> None:
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid Fleet version: {version!r}")
    if not REPOSITORY.fullmatch(repository):
        raise ValueError(f"invalid repository: {repository!r}")
    host = native_target()
    if target != host:
        raise ValueError(f"target: expected native target {host}")
    fleet_formula.prove(repository, version, target, outside_checkout("out", out))


def launcher_pins(pins: Path) -> None:
    for line in fleet_launcher.verify_evidence(fleet_launcher.read_pins(pins), fleet_launcher.PublicGitHub()):
        print(line)


def clean_install(stage: str, repository: str, version: str, target: str, out: Path, pins_path: Path) -> None:
    pins = fleet_launcher.read_pins(pins_path)
    if repository not in fleet_install.REPOSITORIES:
        raise ValueError(f"expected repository {' or '.join(fleet_install.REPOSITORIES)}, got {repository!r}")
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid Fleet version: {version!r}")
    host = native_target()
    if target != host:
        raise ValueError(f"expected native target {host}")
    out = outside_checkout("out", out)
    if stage == "preflight":
        # The staged bundle proves both repository modes before anything is published.
        repositories, source, mode = (
            fleet_install.REPOSITORIES,
            fleet_install.loopback(version, target, out),
            "loopback",
        )
    else:
        repositories, source, mode = (repository,), fleet_install.public, "published"
    fleet_install.clean_install(repositories, version, target, out, pins, fleet_launcher.PublicGitHub(), source, mode)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="stage", required=True)
    for stage, arguments in (
        ("build", ("version", "target", "work")),
        ("pack", ("version", "target", "work", "out")),
        ("check", ("target", "out")),
        ("smoke", ("version", "target", "out")),
        ("collect", ("run_id", "version", "commit", "incoming", "dest")),
        ("formula", ("repository", "version", "target", "out")),
        ("launcher-pins", ("pins",)),
        ("preflight", ("repository", "version", "target", "out", "pins")),
        ("install", ("repository", "version", "target", "out", "pins")),
    ):
        command = commands.add_parser(stage)
        for argument in arguments:
            command.add_argument(
                argument, type=Path if argument in {"work", "out", "pins", "incoming", "dest"} else str
            )
    args = parser.parse_args()
    target = getattr(args, "target", "all-targets")  # collect and launcher-pins span every target
    subject = fleet_archive.BOTH_ROLES
    if args.stage == "launcher-pins":
        subject = str(args.pins)
    try:
        if args.stage == "launcher-pins":
            launcher_pins(args.pins)
        elif args.stage in {"preflight", "install"}:
            clean_install(args.stage, args.repository, args.version, args.target, args.out, args.pins)
        elif args.stage == "build":
            build(args.version, args.target, args.work)
        elif args.stage == "pack":
            pack(args.version, args.target, args.work, args.out)
        elif args.stage == "smoke":
            smoke(args.version, args.target, args.out)
        elif args.stage == "check":
            check(args.target, args.out)
        elif args.stage == "collect":
            collect(args.run_id, args.version, args.commit, args.incoming, args.dest)
        else:
            formula(args.repository, args.version, args.target, args.out)
    except fleet_archive.ArchiveError as error:
        print(f"{args.stage} {error.target or target} {error.subject}: {error}", file=sys.stderr)
        return 1
    except fleet_formula.FormulaError as error:
        print(f"{args.stage} {target} {error.subject}: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"{args.stage} {target} {subject}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
