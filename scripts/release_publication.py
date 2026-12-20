"""The checks `release.yml` makes at each protected boundary of a marked release.

Usage (from the repository root, with `GITHUB_REPOSITORY` set and `gh` authenticated where GitHub is read):

  first-attempt <job>             refuse any run attempt but the first
  unpublished <tag>               refuse a release for <tag> visible to this job's token, draft or not
  transfer <checked> <inventory>  copy the 16 checked client files into <inventory>, never overwriting
  inventory <version> <dir>       require exactly the marked inventory and a SHA256SUMS covering it

Exits 0 on success, 1 on a refusal naming the check and 2 on a usage error. Nothing here pushes or publishes.
"""

import filecmp
import hashlib
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from borrowed_proof import TARGETS, listing, object_value, require, string_value

ROLES = ("winter-hub", "winter-runner")
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-rc\.[1-9][0-9]*)?")
TAG = re.compile(r"v" + VERSION.pattern)


def client_files() -> list[str]:
    archives = [f"{role}-{target}.tar.xz" for target in TARGETS for role in ROLES]
    return sorted(name for archive in archives for name in (archive, f"{archive}.sha256"))


def original_files(version: str) -> list[str]:
    wheel_version = version.replace("-rc.", "rc")
    return [
        f"winter_fleet-{wheel_version}-py3-none-any.whl",
        f"winter-fleet-{version}-requirements.txt",
        f"winter-fleet-{version}-requirements-pg.txt",
        f"winter-fleet-{version}.spdx.json",
        f"blizzard-hub-{version}-image.txt",
        f"blizzard-hub-{version}-linux-amd64.spdx.json",
        f"blizzard-hub-{version}-linux-arm64.spdx.json",
        "compat-breaks.json",
    ]


def first_attempt(job: str) -> None:
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    require(
        attempt == "1",
        f"{job} refuses run attempt {attempt or 'unknown'}: a marked release is pushed, published, verified and "
        "installed by its first attempt only; cut the next version or candidate instead",
    )


def unpublished(tag: str) -> None:
    require(TAG.fullmatch(tag), f"invalid tag {tag!r}")
    for value in listing("releases?per_page=100"):
        release = object_value(value, "malformed release listing")
        name = string_value(release.get("tag_name"), "malformed release listing")
        if name == tag:
            state = "a draft" if release.get("draft") is True else "a published release"
            raise ValueError(f"{tag} already has {state}; the version is spent and is never published over")


def transfer(checked: Path, inventory: Path) -> None:
    present = sorted(path.name for path in checked.iterdir())
    require(present == client_files(), f"{checked} does not hold exactly the 16 checked client files: {present}")
    inventory.mkdir(parents=True, exist_ok=True)
    for name in present:
        source, destination = checked / name, inventory / name
        require(source.is_file() and not source.is_symlink(), f"{name} is not a regular file")
        require(not destination.exists() and not destination.is_symlink(), f"{name} is already in the inventory")
        shutil.copyfile(source, destination)
        require(filecmp.cmp(source, destination, shallow=False), f"{name} changed in transfer")


def inventory(version: str, directory: Path) -> None:
    require(VERSION.fullmatch(version), f"invalid version {version!r}")
    expected = sorted([*original_files(version), *client_files()])
    entries = list(directory.iterdir())
    for entry in entries:
        require(entry.is_file() and not entry.is_symlink(), f"{entry.name} is not a regular file")
    present = sorted(entry.name for entry in entries if entry.name != "SHA256SUMS")
    missing, extra = sorted(set(expected) - set(present)), sorted(set(present) - set(expected))
    require(not missing and not extra, f"the inventory is missing {missing} and holds extra {extra}")
    sums = directory / "SHA256SUMS"
    require(sums.is_file(), "the inventory has no SHA256SUMS")
    listed: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line)
        require(match, f"malformed SHA256SUMS line {line!r}")
        assert match is not None
        require(match[2] not in listed, f"SHA256SUMS lists {match[2]} twice")
        listed[match[2]] = match[1]
    require(sorted(listed) == expected, f"SHA256SUMS does not cover exactly the inventory: {sorted(listed)}")
    for name, digest in listed.items():
        actual = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        require(actual == digest, f"{name} hashes to {actual}, SHA256SUMS says {digest}")


def _first_attempt(args: list[str]) -> None:
    first_attempt(args[0])


def _unpublished(args: list[str]) -> None:
    unpublished(args[0])


def _transfer(args: list[str]) -> None:
    transfer(Path(args[0]), Path(args[1]))


def _inventory(args: list[str]) -> None:
    inventory(args[0], Path(args[1]))


COMMANDS: dict[str, tuple[int, Callable[[list[str]], None]]] = {
    "first-attempt": (1, _first_attempt),
    "unpublished": (1, _unpublished),
    "transfer": (2, _transfer),
    "inventory": (2, _inventory),
}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS or len(argv) - 1 != COMMANDS[argv[0]][0]:
        print(f"usage: release_publication.py {{{','.join(COMMANDS)}}} ...", file=sys.stderr)
        return 2
    try:
        COMMANDS[argv[0]][1](argv[1:])
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, UnicodeError) as error:
        print(f"release-publication {argv[0]}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
