"""The winter-binding tier's gate and its two bindings, each over a real CLI, skipped where that CLI is not found.

Discovery lives only here; the platform tiers (service, crash) never look for winter.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.child_launch import env_git, winter_cli
from winter_fleet.runner.environments.checks import ICheckInspection
from winter_fleet.runner.environments.internal.git import ENV_GIT_TIMEOUT
from winter_fleet.runner.environments.internal.winter_commands import WINTER, WINTER_WORKSPACE, WinterCommands
from winter_fleet.runner.environments.internal.winter_provider import WinterWorkspaceProvider

GATE_VAR = "BLIZZARD_WINTER_BINDING"
SOURCE_VAR = "BLIZZARD_MOCK_WINTER_SOURCE"
VERSION_VAR = "BLIZZARD_MOCK_WORKSPACE_VERSION"

_REPO = Path(__file__).resolve().parents[2]

winter_binding_gate = pytest.mark.skipif(
    os.environ.get(GATE_VAR) != "1",
    reason=f"the winter-binding tier is local-only; set {GATE_VAR}=1 (see mise run winter-binding)",
)


def winter_source() -> Path | None:
    """A local winter workspace to clone: ``$BLIZZARD_MOCK_WINTER_SOURCE``'s, else the nearest enclosing one."""
    explicit = os.environ.get(SOURCE_VAR)
    start = Path(explicit).resolve() if explicit else _REPO
    for directory in [start, *start.parents]:
        if (directory / ".winter" / "config.toml").is_file() and (directory / "tools" / "winter-cli").is_dir():
            return directory
    return None


def workspace_version() -> str | None:
    """The workspace version to pin: ``$BLIZZARD_MOCK_WORKSPACE_VERSION``'s, else the installed one selected here."""
    explicit = os.environ.get(VERSION_VAR)
    if explicit:
        return explicit
    if shutil.which("winter") is None:
        return None
    current = subprocess.run(["winter", "current"], cwd=_REPO, capture_output=True, text=True)
    selected = re.search(r"^workspace (\S+) .*\binstalled$", current.stdout, re.MULTILINE)
    return selected[1] if selected else None


def _clone_source(workspace: Path) -> None:
    source = _require_source()
    subprocess.run(["git", "clone", "--quiet", source, str(workspace)], check=True, capture_output=True, text=True)
    (workspace / ".winter" / "config.lock").unlink(missing_ok=True)


def _pin_version(workspace: Path) -> None:
    version = _require_version()
    (workspace / ".winter").mkdir(parents=True)
    (workspace / ".winterrc").write_text(f'[versions]\nworkspace = "{version}"\n')


def _require_source() -> str:
    source = winter_source()
    if source is None:
        pytest.skip(f"no local winter source found; set {SOURCE_VAR}")
    return str(source)


def _require_version() -> str:
    version = workspace_version()
    if version is None:
        pytest.skip(f"no installed winter workspace version found; set {VERSION_VAR}")
    return version


@dataclass(frozen=True)
class WinterBinding:
    """One winter provider under test: the ``provider`` name a host file selects it by, how a bare workspace directory
    comes to hold its CLI, and how the mock fixture is told to mint for it."""

    provider: str
    commands: WinterCommands
    vendored: bool
    setup: tuple[str, ...]
    prepare: Callable[[Path], None]
    fixture_option: str
    fixture_value: Callable[[], str]

    def fixture_args(self) -> list[str]:
        """The ``blizzard-mock-fixture`` option that mints for this binding, or a skip where its CLI is absent."""
        return [self.fixture_option, self.fixture_value()]

    def workspace(self, tmp_path: Path, config: str) -> Path:
        """A real workspace holding ``config``, its source checkouts cloned; a skip where the CLI is not found."""
        workspace = tmp_path / "workspace"
        self.prepare(workspace)
        (workspace / ".winter" / "config.toml").write_text(config)
        winter_cli(vendored=self.vendored).run(workspace, self.setup)
        return workspace

    def over(
        self,
        workspace: Path,
        env_pool: Sequence[str],
        *,
        spawn_root: str = "",
        inspection: ICheckInspection | None = None,
    ) -> WinterWorkspaceProvider:
        """The provider over ``workspace``, driving the real CLI and git."""
        return WinterWorkspaceProvider(
            str(workspace),
            env_pool=env_pool,
            base_branch="main",
            spawn_root=spawn_root,
            winter=winter_cli(vendored=self.vendored),
            commands=self.commands,
            git=env_git(ENV_GIT_TIMEOUT),
            inspection=inspection,
        )


BINDINGS = (
    WinterBinding(
        provider="winter",
        commands=WINTER,
        vendored=True,
        setup=("ws", "init"),
        prepare=_clone_source,
        fixture_option="--winter-source",
        fixture_value=_require_source,
    ),
    WinterBinding(
        provider="winter-workspace",
        commands=WINTER_WORKSPACE,
        vendored=False,
        setup=("workspace", "setup"),
        prepare=_pin_version,
        fixture_option="--workspace-version",
        fixture_value=_require_version,
    ),
)

each_binding = pytest.mark.parametrize("binding", BINDINGS, ids=lambda binding: binding.provider)
