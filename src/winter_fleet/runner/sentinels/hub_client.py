"""Pin the installed native client before a conversation can receive a wake."""

from collections.abc import Mapping
from pathlib import Path

from packaging.version import InvalidVersion, Version

from winter_fleet import __version__
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.child_processes import ChildLaunchError, IChildProcesses

_log = get_logger("winter_fleet.runner.sentinels")
_PROBE_SECONDS = 5


def hub_client(data_dir: Path, children: IChildProcesses, service_env: Mapping[str, str]) -> Path | None:
    """Resolve once with the service's PATH and HOME. Only the returned executable may receive a wake token."""
    env = ChildEnv(tuple((name, service_env.get(name, "")) for name in ("PATH", "HOME")))
    try:
        selected = children.run(["winter", "--offline", "which", "hub"], cwd=data_dir, env=env, timeout=_PROBE_SECONDS)
    except ChildLaunchError:
        _log.warning("winter launcher unavailable")
        return None
    path = Path(selected.stdout.rstrip("\n"))
    if selected.exit_code != 0 or not path.is_absolute():
        _log.warning("native hub client is not installed")
        return None
    try:
        client = path.resolve(strict=True)
        probe = children.run([str(client), "--version"], cwd=data_dir, env=env, timeout=_PROBE_SECONDS)
    except (OSError, ValueError):
        _log.warning("installed native hub client is unavailable")
        return None
    name, _, release = probe.stdout.strip().partition(" ")
    if probe.exit_code != 0 or name != "winter-hub":
        _log.warning("native hub client version probe failed")
        return None
    try:
        version = Version(release)
    except InvalidVersion:
        _log.warning("invalid native hub client version")
        return None
    if version < Version(__version__):
        _log.warning("native hub client is older than the runner", client=str(version), runner=__version__)
        return None
    return client
