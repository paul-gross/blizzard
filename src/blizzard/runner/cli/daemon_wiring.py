"""Daemon-client command registrations over the command's borrowed target."""

from blizzard.foundation.registry.interface import Lifetime, Registry, port
from blizzard.runner.cli.daemon import DaemonDoor, DaemonTarget

TARGET = port(DaemonTarget)


def register(registry: Registry) -> None:
    registry.context(TARGET, lifetime=Lifetime.COMMAND)
    registry.service(DaemonDoor, lifetime=Lifetime.COMMAND)
