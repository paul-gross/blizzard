"""Daemon-client command registrations over the command's borrowed target."""

from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.runner.cli.daemon import DaemonDoor, DaemonTarget

TARGET = port(DaemonTarget)


def register(registry: Registry) -> None:
    registry.context(TARGET, lifetime=Lifetime.COMMAND)
    registry.service(DaemonDoor, lifetime=Lifetime.COMMAND)
