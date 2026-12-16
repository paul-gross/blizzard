"""Stamp a disposable Fleet Cargo workspace for a native release."""

import json
import re
import subprocess
import tomllib
from pathlib import Path
from typing import cast

_CLIENTS = ("winter-hub", "winter-runner")
_MEMBERS = {*_CLIENTS, "fleet-cli-core", "fleet-cli-domain"}


def stamp(tree: Path, version: str, env: dict[str, str]) -> None:
    """Allow only the workspace version and its local lock entries to change."""
    subprocess.run(["cargo", "fetch", "--locked"], cwd=tree, env=env, check=True)
    lock = tree / "Cargo.lock"
    expected = tomllib.loads(lock.read_text())
    for package in expected.get("package", []):
        if "source" not in package and package.get("name") in _MEMBERS:
            package["version"] = version

    manifest = tree / "Cargo.toml"
    original = manifest.read_text()
    parsed = tomllib.loads(original)
    match parsed:
        case {"workspace": {"package": {"version": str()} as package_info}}:
            package_info["version"] = version
        case _:
            raise ValueError("Cargo.toml: missing [workspace.package].version")
    stamped = re.sub(
        r'(?m)^(version[ \t]*=[ \t]*)"[^"\n]*"',
        lambda match: match[1] + json.dumps(version),
        original,
    )
    if tomllib.loads(stamped) != parsed:
        raise ValueError("Cargo.toml: could not isolate [workspace.package].version")
    manifest.write_text(stamped)

    subprocess.run(["cargo", "update", "--workspace", "--offline"], cwd=tree, env=env, check=True)
    if tomllib.loads(lock.read_text()) != expected:
        raise ValueError("Cargo.lock: unexpected changes beyond workspace versions")

    result = subprocess.run(
        ["cargo", "metadata", "--locked", "--offline", "--format-version", "1", "--no-deps"],
        cwd=tree,
        env=env,
        stdout=subprocess.PIPE,
        check=True,
    )
    # --no-deps restricts packages to workspace members.
    metadata = json.loads(result.stdout)
    if not isinstance(metadata, dict) or not isinstance(cast(dict[str, object], metadata).get("packages"), list):
        raise ValueError("cargo metadata: invalid packages")
    packages = cast(list[object], metadata["packages"])
    versions: dict[str, list[str]] = {name: [] for name in _CLIENTS}
    for package in packages:
        match package:
            case {"name": str(name), "version": str(value)}:
                if name in versions:
                    versions[name].append(value)
            case _:
                raise ValueError("cargo metadata: invalid package")
    for name, reported in versions.items():
        if reported != [version]:
            raise ValueError(f"cargo metadata: expected {name} {version}, got {reported}")
