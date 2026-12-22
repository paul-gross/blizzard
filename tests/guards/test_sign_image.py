"""The image-signing script's retries, against a stand-in ``cosign`` that fails a set number of times."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.support.repo_files import repo_root

_SCRIPT = repo_root() / "scripts" / "sign-image.sh"
_IMAGE = "ghcr.io/example/hub@sha256:" + "a" * 64


def _sign(tmp_path: Path, *, failures: int, image: str = _IMAGE) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the script; the second value is each ``cosign`` and ``sleep`` call in order."""
    calls = tmp_path / "calls"
    calls.touch()
    stand_ins = {
        "cosign": f'echo "cosign $*" >> "{calls}"\n[ "$(grep -c ^cosign "{calls}")" -gt {failures} ]\n',
        "sleep": f'echo "sleep $*" >> "{calls}"\n',
    }
    for name, body in stand_ins.items():
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\n{body}")
        path.chmod(0o755)
    result = subprocess.run(
        [str(_SCRIPT), image], env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, capture_output=True, text=True
    )
    return result, calls.read_text().splitlines()


def test_a_first_success_signs_once(tmp_path: Path) -> None:
    result, calls = _sign(tmp_path, failures=0)
    assert result.returncode == 0, result.stderr
    assert calls == [f"cosign sign --yes --recursive {_IMAGE}"]


def test_a_passing_failure_is_retried_with_a_growing_wait(tmp_path: Path) -> None:
    result, calls = _sign(tmp_path, failures=3)
    assert result.returncode == 0, result.stderr
    signing = f"cosign sign --yes --recursive {_IMAGE}"
    assert calls == [signing, "sleep 15", signing, "sleep 30", signing, "sleep 60", signing]


def test_a_lasting_failure_fails_the_step(tmp_path: Path) -> None:
    result, calls = _sign(tmp_path, failures=99)
    assert result.returncode == 1
    assert len([call for call in calls if call.startswith("cosign")]) == 4


def test_a_reference_without_a_digest_is_refused(tmp_path: Path) -> None:
    result, calls = _sign(tmp_path, failures=0, image="ghcr.io/example/hub:edge")
    assert result.returncode == 2
    assert calls == []
