"""The host-directory administration ``init`` and ``migrate`` act through, over what the carrier lends it. It holds no
store: the store it administers is the thing that moves."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.flags import FlagRegistry
from winter_fleet.foundation.store.migrations import MigrationRunner
from winter_fleet.runner.cli.daemon import Door, daemon_holding
from winter_fleet.runner.runtime import Runtime


@dataclass(frozen=True)
class HostDirectoryCarrier:
    """What the carrier lends the administration: the door a pre-host daemon is probed through, the flag registry
    and strict mode every load of the host file reads under, and the store's migrations at a URL."""

    door: Door
    flag_registry: FlagRegistry
    strict: bool
    migrations: Callable[[str], MigrationRunner]


@dataclass(frozen=True)
class HostDirectories:
    """The administration of whichever host directory a verb names, over the carrier's inputs."""

    carrier: HostDirectoryCarrier

    def of(self, root: Path, *, hub_url: str | None = None, projects: tuple[str, ...] | None = None) -> Runtime:
        """The host directory ``root`` administered with the carrier's probe for a pre-host daemon on its
        ``runner.sock``."""
        door = self.carrier.door
        return Runtime(
            root,
            hub_url=hub_url,
            projects=projects,
            holder=lambda sock: daemon_holding(sock, door),
            flag_registry=self.carrier.flag_registry,
            strict=self.carrier.strict,
            migrations=self.carrier.migrations,
        )
