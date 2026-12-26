"""Offline selection and version admission through the real child launcher."""

from pathlib import Path

import pytest
from structlog.testing import capture_logs

from winter_fleet import __version__
from winter_fleet.foundation.clock import SystemMonotonicClock
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses
from winter_fleet.runner.sentinels.hub_client import hub_client


def _executable(path: Path, script: str) -> None:
    path.write_text("#!/bin/sh\nset -eu\n" + script)
    path.chmod(0o700)


def _launcher(root: Path) -> None:
    _executable(
        root / "winter",
        """test "$*" = "--offline which hub"
test "$PWD" = "$HOME"
test -z "${WH_TOKEN+x}"
read -r client < .winterrc
echo "$client"
""",
    )


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("absent", "winter launcher unavailable"),
        ("uninstalled", "native hub client is not installed"),
        ("missing", "installed native hub client is unavailable"),
        ("0.0.1", "native hub client is older than the runner"),
        ("unknown", "invalid native hub client version"),
    ],
)
def test_declines_untrusted_client(tmp_path: Path, case: str, reason: str) -> None:
    if case != "absent":
        _launcher(tmp_path)
    client = tmp_path / "hub"
    if case != "uninstalled":
        (tmp_path / ".winterrc").write_text(f"{client}\n")
    if case != "missing":
        _executable(client, f"echo winter-hub {case}")
    with capture_logs() as logs:
        assert (
            hub_client(
                tmp_path,
                SubprocessChildProcesses(SystemMonotonicClock()),
                {"PATH": str(tmp_path), "HOME": str(tmp_path)},
            )
            is None
        )
    assert logs[-1]["event"] == reason


@pytest.mark.parametrize("version", [__version__, "999.0.0"])
def test_selection_survives_launcher_changes(tmp_path: Path, version: str) -> None:
    _launcher(tmp_path)
    client = tmp_path / "hub"
    _executable(client, f'if test "$1" = --version; then echo winter-hub {version}; else echo pinned; fi')
    selection = tmp_path / ".winterrc"
    selection.write_text(f"{client}\n")
    children = SubprocessChildProcesses(SystemMonotonicClock())
    selected = hub_client(tmp_path, children, {"PATH": str(tmp_path), "HOME": str(tmp_path), "WH_TOKEN": "private"})
    assert selected == client
    selection.write_text("/missing\n")
    result = children.run([str(selected), "status"], cwd=tmp_path, env=ChildEnv(()), timeout=5)
    assert result.stdout == "pinned\n"
