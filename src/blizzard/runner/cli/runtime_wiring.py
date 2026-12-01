"""``init`` and ``migrate`` registrations: the host-directory administration over the carrier's borrowed inputs."""

from blizzard.foundation.registry.interface import Lifetime, Registry, port
from blizzard.runner.cli.host_directories import HostDirectories, HostDirectoryCarrier

CARRIER = port(HostDirectoryCarrier)


def register(registry: Registry) -> None:
    registry.context(CARRIER, lifetime=Lifetime.COMMAND)
    registry.service(HostDirectories, lifetime=Lifetime.COMMAND)
