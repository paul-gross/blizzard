"""Production loopback transport for OpenCode compatibility commands."""

from dataclasses import dataclass

from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.runner.harness.opencode.compatibility.loopback import ILoopbackTransport, UrllibLoopbackTransport


def loopback_transport() -> ILoopbackTransport:
    return UrllibLoopbackTransport()


@dataclass(frozen=True)
class LoopbackOverride:
    loopback: ILoopbackTransport | None


LOOPBACK_OVERRIDE = port(LoopbackOverride)


def _loopback(override: LoopbackOverride) -> ILoopbackTransport:
    return override.loopback if override.loopback is not None else loopback_transport()


def register(registry: Registry) -> None:
    registry.context(LOOPBACK_OVERRIDE, lifetime=Lifetime.COMMAND)
    registry.factory(_loopback, lifetime=Lifetime.COMMAND)
