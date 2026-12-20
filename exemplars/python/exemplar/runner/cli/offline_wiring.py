"""Registrations for an offline verb's read of a stopped host store."""

# exemplar: bzh:dependency-injection — the area registers only its service; the root supplies what it takes.

from __future__ import annotations

import click

from winter_fleet.foundation.registry.interface import Lifetime, Registry
from winter_fleet.runner.stores import IRunnerAudit


class RunnerRoster:
    def __init__(self, audit: IRunnerAudit) -> None:
        self._audit = audit

    def show(self) -> None:
        for runner_id in self._audit.named_runners():
            click.echo(runner_id)


def register(registry: Registry) -> None:
    registry.service(RunnerRoster, lifetime=Lifetime.PROCESS)
