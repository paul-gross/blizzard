"""Ruff's ``TID251``, run with its own config over ``hub/work_sources/``, keeps the work-source family off
``winter_fleet.hub.forge`` (``bzh:forge-rate-budget``). The guard runs the pinned ruff over source placed at real repo
paths, and holds the ``import-boundaries`` task to the config and subtree it judges."""

from __future__ import annotations

import shlex
import subprocess
import tomllib

import pytest

from tests.support.repo_files import repo_root

_CONFIG = "contracts/import-boundaries/work-sources.toml"
_SUBTREE = "src/winter_fleet/hub/work_sources"
_NEW_MODULE = f"{_SUBTREE}/a_new_module.py"
_NEW_ADAPTER = f"{_SUBTREE}/internal/a_new_adapter.py"

_BANNED = {
    "plain": "import winter_fleet.hub.forge\n",
    "plain submodule": "import winter_fleet.hub.forge.budget\n",
    "plain aliased": "import winter_fleet.hub.forge.budget as b\n",
    "from": "from winter_fleet.hub.forge import budget\n",
    "from submodule": "from winter_fleet.hub.forge.auth import ForgeScope\n",
    "from aliased": "from winter_fleet.hub.forge.auth import ForgeScope as S\n",
    "parent package": "from winter_fleet.hub import forge\n",
    "parent package aliased": "from winter_fleet.hub import forge as f\n",
    "type checking only": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from winter_fleet.hub.forge.budget import ForgeBudgets\n"
    ),
}

#: Relative forms, written for a module directly under the subtree.
_BANNED_RELATIVE = {
    "relative from package": "from ..forge import auth\n",
    "relative from submodule": "from ..forge.auth import ForgeScope as S\n",
    "relative parent package": "from .. import forge\n",
}

_PERMITTED = {
    "the family's own ports": (
        _NEW_MODULE,
        "from winter_fleet.hub.work_sources.authorizations import IWorkSourceAuthorizations\n"
        "from winter_fleet.hub.work_sources.rate_gate import IWorkSourceRateBudgets\n"
        "from winter_fleet.hub.work_sources.refusal_reader import IWorkSourceRefusalReaders\n",
    ),
    "a name sharing the prefix": (_NEW_MODULE, "import winter_fleet.hub.forgery\n"),
}


def _lint(path: str, source: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "--frozen", "ruff", "check", "--no-cache", "--config", _CONFIG, "--stdin-filename", path, "-"],
        input=source,
        capture_output=True,
        text=True,
        cwd=repo_root(),
        check=False,
    )


def _assert_banned(path: str, source: str) -> None:
    result = _lint(path, source)
    assert result.returncode == 1 and "TID251" in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("path", [_NEW_MODULE, _NEW_ADAPTER])
@pytest.mark.parametrize("form", sorted(_BANNED))
def test_a_work_source_module_cannot_import_the_forge(path: str, form: str) -> None:
    _assert_banned(path, _BANNED[form])


@pytest.mark.parametrize("form", sorted(_BANNED_RELATIVE))
def test_a_relative_import_of_the_forge_is_banned_too(form: str) -> None:
    _assert_banned(_NEW_MODULE, _BANNED_RELATIVE[form])


@pytest.mark.parametrize("case", sorted(_PERMITTED))
def test_a_work_source_module_may_import_what_is_not_the_forge(case: str) -> None:
    path, source = _PERMITTED[case]
    result = _lint(path, source)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_task_scans_only_the_work_source_subtree_so_forge_owner_code_is_never_judged() -> None:
    assert _task_command() == ["uv", "run", "ruff", "check", "--config", _CONFIG, _SUBTREE]


def test_the_work_source_subtree_is_clean() -> None:
    result = subprocess.run(
        ["uv", "run", "--frozen", "ruff", "check", "--no-cache", "--config", _CONFIG, _SUBTREE],
        capture_output=True,
        text=True,
        cwd=repo_root(),
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _task_command() -> list[str]:
    tasks = tomllib.loads((repo_root() / "mise.toml").read_text())["tasks"]
    return shlex.split(tasks["import-boundaries"]["run"])
