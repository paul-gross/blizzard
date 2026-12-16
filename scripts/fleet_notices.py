"""Render the shared Fleet client notices from the stamped Cargo workspace."""

import argparse
import hashlib
import subprocess
import tarfile
import tempfile
from pathlib import Path

CARGO_ABOUT_VERSION = "0.9.3"
CRATE_SHA256 = "f2309e4e7cd6fbb25c4c8d68e69c728936dec58a0cb7940dcb382d5be32aa52b"


def install(prefix: Path) -> None:
    """Provision the same locked source distribution even on hosts without a vendor binary."""
    name = f"cargo-about-{CARGO_ABOUT_VERSION}"
    with tempfile.TemporaryDirectory() as scratch:
        archive = Path(scratch) / f"{name}.crate"
        subprocess.run(
            [
                "curl",
                "--fail",
                "--connect-timeout",
                "10",
                "--max-time",
                "120",
                "--output",
                str(archive),
                f"https://static.crates.io/crates/cargo-about/{archive.name}",
            ],
            check=True,
        )
        if hashlib.sha256(archive.read_bytes()).hexdigest() != CRATE_SHA256:
            raise ValueError(f"{archive.name}: SHA-256 mismatch")
        with tarfile.open(archive) as source:
            source.extractall(scratch, filter="data")
        command = ["cargo", "install", "--locked", "--features", "cli", "--bin", "cargo-about"]
        subprocess.run([*command, "--path", str(Path(scratch) / name), "--root", str(prefix)], check=True)
        check_version(prefix / "bin/cargo-about", Path.cwd(), None)


def check_version(tool: Path, tree: Path, env: dict[str, str] | None) -> None:
    version = subprocess.check_output([tool, "--version"], cwd=tree, env=env, encoding="utf-8").strip()
    if version != f"cargo-about {CARGO_ABOUT_VERSION}":
        raise ValueError(f"expected cargo-about {CARGO_ABOUT_VERSION}, got {version!r}")


def generate(root: Path, tree: Path, env: dict[str, str], output: Path) -> None:
    policy = root.resolve() / "packaging" / "fleet"
    check_version(Path("cargo-about"), tree, env)

    notices = subprocess.check_output(
        [
            "cargo-about",
            "generate",
            "--workspace",
            "--frozen",
            "--fail",
            "--config",
            policy / "about.toml",
            policy / "about.hbs",
        ],
        cwd=tree,
        env=env,
        encoding="utf-8",
    )
    if not notices.strip():
        raise ValueError("cargo-about generated empty third-party notices")
    output.write_text(notices, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Install pinned cargo-about; add PREFIX/bin to PATH before build.")
    parser.add_argument("prefix", type=Path, metavar="PREFIX")
    install(parser.parse_args().prefix)
