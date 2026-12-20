from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_FIXTURES = repo_root() / "tests" / "fixtures" / "route_clause"
_ROOT = repo_root()
_VALE = shutil.which("vale")
_REQUIRED = os.environ.get("BLIZZARD_REQUIRE_VALE") == "1"

pytestmark = pytest.mark.skipif(
    _VALE is None and not _REQUIRED,
    reason="vale is not installed; `mise run process-ref-lint` runs this module with it",
)

_HUB = "src/winter_fleet/hub/cli/sample.py"
_RUNNER = "src/winter_fleet/runner/cli/sample.py"
_ELSEWHERE = "src/winter_fleet/cli/sample.py"


def _hits(tmp_path: Path, fixture: str, at: str) -> list[dict[str, object]]:
    assert _VALE is not None, "vale is required here: install it (mise install) or unset BLIZZARD_REQUIRE_VALE"
    shutil.copy(_ROOT / ".vale.ini", tmp_path / ".vale.ini")
    shutil.copytree(_ROOT / "styles", tmp_path / "styles")
    target = tmp_path / at
    target.parent.mkdir(parents=True)
    shutil.copy(_FIXTURES / fixture, target)
    out = subprocess.run([_VALE, "--output=JSON", at], cwd=tmp_path, capture_output=True, text=True, check=False)
    return json.loads(out.stdout).get(at, []) if out.stdout.strip() else []


def _route(alerts: list[dict[str, object]]) -> list[dict[str, object]]:
    return [a for a in alerts if a["Check"] == "Blizzard.RouteClause"]


@pytest.mark.parametrize("at", [_HUB, _RUNNER])
def test_every_audited_spelling_is_rejected_in_each_cli_directory(tmp_path: Path, at: str) -> None:
    assert len(_route(_hits(tmp_path, "positive.py.txt", at))) == 7


@pytest.mark.parametrize("at", [_HUB, _RUNNER])
def test_near_misses_and_status_handling_pass_in_each_cli_directory(tmp_path: Path, at: str) -> None:
    assert _route(_hits(tmp_path, "negative.py.txt", at)) == []


def test_the_clause_is_allowed_outside_the_two_cli_directories(tmp_path: Path) -> None:
    assert _route(_hits(tmp_path, "positive.py.txt", _ELSEWHERE)) == []


@pytest.mark.parametrize("at", [_HUB, _RUNNER])
def test_the_other_blizzard_rules_still_fire_in_the_cli_directories(tmp_path: Path, at: str) -> None:
    checks = {a["Check"] for a in _hits(tmp_path, "scope.py.txt", at)}
    assert {"Blizzard.RouteClause", "Blizzard.ChangeHistory"} <= checks


def test_generated_run_snapshots_are_excluded_from_the_directory_scan(tmp_path: Path) -> None:
    assert _VALE is not None
    shutil.copy(_ROOT / ".vale.ini", tmp_path / ".vale.ini")
    shutil.copytree(_ROOT / "styles", tmp_path / "styles")
    for name in ("tests/authored.py", "tests/.run/id/current-daemons/venv/lib/copied.py"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(_FIXTURES / "scope.py.txt", target)
    out = subprocess.run([_VALE, "--output=JSON", "."], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert out.returncode == 1
    alerts = json.loads(out.stdout)
    assert any(a["Check"] == "Blizzard.ChangeHistory" for a in alerts["tests/authored.py"])
    assert not alerts.get("tests/.run/id/current-daemons/venv/lib/copied.py")
