"""``scripts/postgres-migration-fixtures.sh`` — which pytest sessions each selection runs, and what a failure leaves
running, with a stand-in ``uv`` on ``PATH``."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_SCRIPT = repo_root() / "scripts" / "postgres-migration-fixtures.sh"


def _run(tmp_path: Path, *args: str, failing: str = "") -> tuple[int, list[str]]:
    log = tmp_path / "calls"
    stub = tmp_path / "uv"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$BLIZZARD_TEST_STORE_BACKEND $BLIZZARD_RUN_RETIRED_MIGRATION_TESTS $*" >> "$UV_LOG"\n'
        '[ -z "$UV_FAILING" ] || [[ "$*" != *"$UV_FAILING"* ]]\n'
    )
    stub.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}", UV_LOG=str(log), UV_FAILING=failing)
    result = subprocess.run([str(_SCRIPT), *args], env=env, capture_output=True, text=True, check=False)
    return result.returncode, log.read_text().splitlines() if log.exists() else []


_CENSUS = (
    "both 1 run --extra postgres pytest -n auto --migration-census --refuse-store-backend-skips "
    "src/winter_fleet/hub/store/migrations/tests/ src/winter_fleet/runner/store/migrations/tests/"
)
_BACKENDS = (
    "both 1 run --extra postgres pytest -n auto -m store_backends --refuse-store-backend-skips "
    "--deselect=src/winter_fleet/hub/store/migrations/tests/ --deselect=src/winter_fleet/runner/store/migrations/tests/"
)


@pytest.mark.parametrize(
    ("args", "calls"),
    [((), [_CENSUS, _BACKENDS]), (("census",), [_CENSUS]), (("backends",), [_BACKENDS])],
)
def test_each_selection_runs_its_passes(tmp_path: Path, args: tuple[str, ...], calls: list[str]) -> None:
    assert _run(tmp_path, *args) == (0, calls)


@pytest.mark.parametrize("failing", ["--migration-census", "store_backends"])
def test_either_failing_pass_fails_the_run_after_both_ran(tmp_path: Path, failing: str) -> None:
    assert _run(tmp_path, failing=failing) == (1, [_CENSUS, _BACKENDS])


def test_an_unknown_selection_runs_nothing(tmp_path: Path) -> None:
    assert _run(tmp_path, "cenus") == (2, [])
