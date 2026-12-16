"""Release workspace rejection cases at the Cargo boundary."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.fleet_workspace import stamp


@pytest.mark.parametrize(
    ("checksum", "runner_version", "error"),
    [
        ("changed", "1.0.0", "Cargo.lock"),
        ("original", "0.1.0", "winter-runner"),
    ],
)
def test_rejects_stamp_drift(tmp_path: Path, checksum: str, runner_version: str, error: str) -> None:
    (tmp_path / "Cargo.toml").write_text('[workspace.package]\nversion = "0.1.0"\n')
    lock = tmp_path / "Cargo.lock"
    original = """
[[package]]
name = "winter-runner"
version = "0.1.0"
[[package]]
name = "external"
version = "0.1.0"
source = "registry+example"
checksum = "original"
"""
    lock.write_text(original)

    def cargo(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[1] == "update":
            lock.write_text(original.replace("0.1.0", "1.0.0", 1).replace("original", checksum))
        packages = [
            {"name": "winter-hub", "version": "1.0.0"},
            {"name": "winter-runner", "version": runner_version},
        ]
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps({"packages": packages}))

    with patch("scripts.fleet_workspace.subprocess.run", cargo), pytest.raises(ValueError, match=error):
        stamp(tmp_path, "1.0.0", {})
