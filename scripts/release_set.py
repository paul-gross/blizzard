#!/usr/bin/env python3
"""Check one complete release set against its publisher: before publishing, after publishing, and the rollback image.

Usage, from the repository root:

  staged <version> <directory>   the files a release would attach, for the publisher `fleet-cli-release.toml` names
  published <tag>                a public release: `verify-release.sh`, then its eight published install records
  prior <image>@sha256:<digest>  pull a retained image and check its signature against the publisher that made it

`staged` reads only local files, so it proves names, addresses, versions and checksums, never provenance. `published`
and `prior` need the network, `gh` and `cosign`, and `prior` needs Docker. `published` looks the tag up on
RELEASE_LOOKUP_REPO, as `verify-release.sh` does. Exits 0 on success and 1 on the first refusal.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Callable
from email.parser import BytesParser
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from fleet_archive import ROLES, TARGETS, ArchiveError, archive_name, bundle, check
from fleet_launcher import PUBLISHERS, read_pins
from release_publication import TAG, inventory

MARKER = "fleet-cli-release.toml"
WORKFLOWS = (".github/workflows/release.yml", ".github/workflows/push.yml")
ISSUER = "https://token.actions.githubusercontent.com"
_IMAGE = re.compile(r"ghcr\.io/([^/\s:@\"]+/[^/\s:@\"]+)")
_PRIOR = re.compile(r"ghcr\.io/([^/\s:@]+/[^/\s:@]+)(?::([\w.-]+))?@(sha256:[0-9a-f]{64})")
_RECORD = re.compile(r"install record (\{.*\})")

Run = Callable[[list[str]], str]


def run(command: list[str]) -> str:
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


def image_repository(publisher: str) -> str:
    return f"{publisher}-hub"


def tree_publisher(root: Path) -> str:
    """The publisher the tree's marker names, once its workflows push that publisher's image and no other."""
    read_pins(root / MARKER)
    publisher = str(tomllib.loads((root / MARKER).read_text())["publisher"])
    for workflow in WORKFLOWS:
        images = set(_IMAGE.findall((root / workflow).read_text()))
        if images != {image_repository(publisher)}:
            raise ValueError(f"{workflow} names {sorted(images)}, but {MARKER} names publisher {publisher}")
    return publisher


def _wheel(path: Path) -> tuple[str, str]:
    with zipfile.ZipFile(path) as wheel:
        (name,) = (name for name in wheel.namelist() if name.endswith(".dist-info/METADATA"))
        metadata = BytesParser().parsebytes(wheel.read(name))
    return metadata["Name"], metadata["Version"]


def _clients(version: str, directory: Path) -> None:
    # A client archive names no version outside its executable. A stable version is also a prefix of its candidates'.
    built = re.compile(rb"(?<![0-9.])" + re.escape(version).encode() + (rb"" if "-rc." in version else rb"(?!-rc\.)"))
    for target in TARGETS:
        with tempfile.TemporaryDirectory(prefix="release-set-") as scratch:
            for name in bundle(target):
                shutil.copyfile(directory / name, Path(scratch) / name)
            checked = check(target, Path(scratch))
        for role in ROLES:
            (executable,) = (m.data for m in checked[archive_name(role, target)] if m.path.endswith(f"/{role}"))
            if not built.search(executable or b""):
                raise ValueError(f"{archive_name(role, target)} was not built as {version}")


def staged(version: str, directory: Path, publisher: str) -> None:
    """Exactly one release's files, every one naming the same version and publisher."""
    inventory(version, directory)
    image = (directory / f"blizzard-hub-{version}-image.txt").read_text()
    if not re.fullmatch(rf"ghcr\.io/{re.escape(image_repository(publisher))}@sha256:[0-9a-f]{{64}}\n", image):
        raise ValueError(f"the image file does not name one digest of {publisher}'s image: {image!r}")
    pep440 = version.replace("-rc.", "rc")
    wheel = directory / f"winter_fleet-{pep440}-py3-none-any.whl"
    if _wheel(wheel) != ("winter-fleet", pep440):
        raise ValueError(f"{wheel.name} holds {' '.join(_wheel(wheel))}")
    address = f"https://github.com/{publisher}/releases/download/v{version}/{wheel.name}"
    line = f"winter-fleet @ {address} --hash=sha256:{hashlib.sha256(wheel.read_bytes()).hexdigest()}"
    for extra in ("", "-pg"):
        name = f"winter-fleet-{version}-requirements{extra}.txt"
        if (directory / name).read_text().splitlines()[-1] != line:
            raise ValueError(f"{name} does not end with {line!r}")
    _clients(version, directory)


def _marker(lookup: str, tag: str, run: Run) -> str | None:
    """The publisher a tagged tree's marker names, `schema-1` for one that names none, or None without a marker."""
    root: dict[str, Any] = json.loads(run(["gh", "api", f"repos/{lookup}/git/trees/{tag}"]))
    if MARKER not in {entry["path"] for entry in root["tree"]}:
        return None
    raw = ["gh", "api", "-H", "Accept: application/vnd.github.raw", f"repos/{lookup}/contents/{MARKER}?ref={tag}"]
    return str(tomllib.loads(run(raw)).get("publisher", PUBLISHERS[0]))


def installs(lookup: str, tag: str, run: Run = run) -> int:
    """The number of published install records, once a marked tag has exactly the expected eight."""
    publisher = _marker(lookup, tag, run)
    if publisher is None:
        return 0
    version = tag.removeprefix("v")
    listing = f"repos/{lookup}/actions/workflows/release.yml/runs?event=push&branch={tag}"
    runs = json.loads(run(["gh", "api", listing]))["workflow_runs"]
    # A successful marked run ends on the attempt that pushed and published: every later attempt refuses and fails.
    if len(runs) != 1 or runs[0]["conclusion"] != "success":
        raise ValueError(f"{tag} has no single successful release run")
    jobs = json.loads(run(["gh", "api", f"repos/{lookup}/actions/runs/{runs[0]['id']}/jobs?per_page=100"]))["jobs"]
    found: list[dict[str, str]] = []
    for target in TARGETS:
        ids = [job["id"] for job in jobs if job["name"] == f"client-install ({target})"]
        if len(ids) != 1:
            raise ValueError(f"{tag} has {len(ids)} client-install jobs for {target}")
        log = run(["gh", "run", "view", "--repo", lookup, "--job", str(ids[0]), "--log"])
        found += map(json.loads, _RECORD.findall(log))
    release = json.loads(run(["gh", "api", f"repos/{lookup}/releases/tags/{tag}"]))
    digests = {asset["name"]: asset["digest"] for asset in release["assets"]}
    kept = ("run", "commit", "version", "target", "role", "repository", "mode", "archive_sha256", "direct", "launched")
    expected = [
        {
            "run": f"https://github.com/{publisher}/actions/runs/{runs[0]['id']}",
            "commit": runs[0]["head_sha"],
            "version": version,
            "target": target,
            "role": role.removeprefix("winter-"),
            "repository": publisher,
            "mode": "published",
            "archive_sha256": digests[archive_name(role, target)].removeprefix("sha256:"),
            "direct": "passed",
            "launched": "passed",
        }
        for target in TARGETS
        for role in ROLES
    ]
    actual = [{key: record.get(key) for key in kept} for record in found]
    if sorted(map(json.dumps, actual)) != sorted(map(json.dumps, expected)):
        raise ValueError(f"{tag}'s published install records are not the expected eight: {json.dumps(actual)}")
    return len(actual)


def prior(image: str, run: Run = run) -> str:
    """Pull a retained image by digest and verify its signature; returns the identity that signed it."""
    match = _PRIOR.fullmatch(image)
    publisher = match[1].removesuffix("-hub") if match else ""
    if match is None or publisher not in PUBLISHERS or match[1] != image_repository(publisher):
        raise ValueError(f"{image!r} is not a digest of a known publisher's hub image")
    workflows, tag = f"https://github.com/{publisher}/.github/workflows", match[2] or ""
    if TAG.fullmatch(f"v{tag}"):
        identity = ["--certificate-identity", f"{workflows}/release.yml@refs/tags/v{tag}"]
    elif re.fullmatch(r"sha-[0-9a-f]{40}", tag):
        identity = ["--certificate-identity", f"{workflows}/push.yml@refs/heads/master"]
        identity += ["--certificate-github-workflow-sha", tag.removeprefix("sha-")]
    else:
        raise ValueError(f"{image!r} carries neither a version nor a commit tag to check its signer by")
    reference = f"ghcr.io/{match[1]}@{match[3]}"
    run(["docker", "pull", "--quiet", reference])
    run(["cosign", "verify", "--certificate-oidc-issuer", ISSUER, *identity, reference])
    return identity[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    files = commands.add_parser("staged")
    files.add_argument("version")
    files.add_argument("directory", type=Path)
    commands.add_parser("published").add_argument("tag")
    commands.add_parser("prior").add_argument("image")
    args = parser.parse_args()
    try:
        if args.command == "staged":
            publisher = tree_publisher(Path.cwd())
            staged(args.version, args.directory, publisher)
            print(f"OK: {args.version} is one complete release set of {publisher}")
        elif args.command == "published":
            # The verifier refuses a tag before the floor without a lookup, so it goes first.
            subprocess.run([str(Path(__file__).with_name("verify-release.sh")), args.tag], check=True)
            count = installs(os.environ.get("RELEASE_LOOKUP_REPO", PUBLISHERS[-1]), args.tag)
            print(f"OK: {args.tag} has {count} published install records" if count else "OK: no clients to install")
        else:
            print(f"OK: pulled, and signed by {prior(args.image)}")
    except subprocess.CalledProcessError as error:
        print(f"release-set {args.command}: {(error.stderr or str(error)).strip()}", file=sys.stderr)
        return 1
    except (ArchiveError, ValueError, KeyError, OSError, zipfile.BadZipFile) as error:
        print(f"release-set {args.command}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
