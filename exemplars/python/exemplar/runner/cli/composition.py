"""A stand-in runner group owning the worker session."""

# exemplar: bzh:dependency-injection — production adds the command to the runner group's lazy map.

from __future__ import annotations

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.operator_trace import OperatorGroup
from winter_fleet.runner.cli.worker_call import WorkerSession


class RunnerGroup(OperatorGroup):
    def invoke(self, ctx: click.Context) -> object:
        return WorkerSession.begin(ctx, CliCollaborators.of(ctx)).run(lambda: super(RunnerGroup, self).invoke(ctx))


@click.group(
    cls=RunnerGroup,
    lazy={"history": "exemplar.runner.cli.history:history", "leases": "exemplar.runner.cli.leases:leases"},
    trace_root="runner",
    local=frozenset(),
)
def runner() -> None:
    """Talk to the runner."""
