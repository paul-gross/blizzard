"""Registrations for a stopped host's read of its runners' names."""

# exemplar: bzh:dependency-injection — the area registers its service at PROCESS; the root supplies the roster.

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Registry
from winter_fleet.runner.hosting.roster import IReadHostRoster


class StoredNames:
    def __init__(self, roster: IReadHostRoster) -> None:
        self._roster = roster

    def names(self) -> list[str]:
        roster = self._roster.read()
        return [roster.name_of(runner_id) for runner_id in roster.named]


def register(registry: Registry) -> None:
    registry.service(StoredNames, lifetime=Lifetime.PROCESS)
