"""A worker command reading its lease's history."""

# exemplar: bzh:dependency-injection — the callback receives only the collaborator it consumes.

from __future__ import annotations

import click

from exemplar.runner.cli.wiring import HistoryReader, register
from winter_fleet.runner.cli.container_command import ContainerWorkerCommand
from winter_fleet.runner.cli.worker_call import WorkerPolicy


@click.command(
    cls=ContainerWorkerCommand,
    collaborators={"reader": HistoryReader},
    area=register,
    policy=WorkerPolicy(verb="history", lease=True, traced=True),
)
def history(reader: HistoryReader) -> None:
    """Read this lease's history."""
    reader.show()
