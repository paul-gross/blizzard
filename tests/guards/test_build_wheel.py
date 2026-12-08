"""``scripts/build-wheel.sh``'s derived version — what a build with no ``BLIZZARD_VERSION`` stamps.

The script runs as far as ``uv build``, with ``git`` and ``uv`` stubbed, so the commit sha is chosen
rather than whatever HEAD happens to hash to.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from packaging.version import Version

from tests.support.repo_files import repo_root

_GIT_STUB = """#!/bin/sh
case "$*" in
  "rev-parse --short=9 HEAD") echo "$STUB_SHA" ;;
esac
"""


@pytest.mark.parametrize("sha", ["039102013", "123456789", "abcdef123"])
def test_the_derived_version_is_already_normalized(tmp_path: Path, sha: str) -> None:
    (tmp_path / "scripts").mkdir()
    shutil.copy(repo_root() / "scripts" / "build-wheel.sh", tmp_path / "scripts")
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name, body in (("git", _GIT_STUB), ("uv", "#!/bin/sh\nexit 1\n")):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    env = {key: value for key, value in os.environ.items() if key != "BLIZZARD_VERSION"}
    env |= {"PATH": f"{stubs}{os.pathsep}{env['PATH']}", "STUB_SHA": sha}

    result = subprocess.run(
        ["bash", str(tmp_path / "scripts" / "build-wheel.sh")], env=env, capture_output=True, text=True
    )

    stamped = re.search(r"Overriding wheel version -> (\S+?)(?:\x1b|$)", result.stdout, re.MULTILINE)
    assert stamped, result.stdout + result.stderr
    version = stamped.group(1)
    assert str(Version(version)) == version
    assert version == f"0.2.0+g{sha}"
