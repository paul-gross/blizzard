"""``blizzard runner takeover``: take over a chunk this runner holds, resuming its session in this terminal."""

from __future__ import annotations

import click
from pydantic import TypeAdapter

from winter_fleet.cli import command_root
from winter_fleet.foundation.registry.scopes import ScopeValues, supply
from winter_fleet.runner.cli.children import RunnerCliCollaborators
from winter_fleet.runner.cli.daemon import DaemonDoor, RunnerDaemon
from winter_fleet.runner.cli.daemon_command import ContainerDaemonCommand
from winter_fleet.runner.process import wiring as process_wiring
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.child_processes import IChildProcesses, ShellCommand
from winter_fleet.wire.runner_status import OpenTakeoverListResponse
from winter_fleet.wire.takeover import (
    CHUNK_NOT_TAKEABLE,
    LIVE_WORKER_CONFLICT,
    SUBMISSION_PENDING,
    TAKEOVER_ENDED,
    TAKEOVER_NOT_FOUND,
    TAKEOVER_OWNER_UNAVAILABLE,
    TakeoverOpenResponse,
)

#: The refusals of opening a takeover, each shown in the runner's own words.
_OPEN_REFUSALS = frozenset({CHUNK_NOT_TAKEABLE, LIVE_WORKER_CONFLICT, SUBMISSION_PENDING, TAKEOVER_OWNER_UNAVAILABLE})


class ContainerTakeoverCommand(ContainerDaemonCommand):
    """The daemon-client command that also launches the session: the carrier's launcher when the invoker supplies one,
    else the production launcher over the command's monotonic clock."""

    def areas(self) -> list[command_root.Area]:
        return [*super().areas(), process_wiring.register]

    def values(self, ctx: click.Context) -> ScopeValues:
        carrier = RunnerCliCollaborators.provided(ctx)
        override = process_wiring.LauncherOverride(carrier.children if carrier else None)
        return ScopeValues((*super().values(ctx).items, supply(process_wiring.LAUNCHER_OVERRIDE, override)))


@click.command(cls=ContainerTakeoverCommand, collaborators={"door": DaemonDoor, "children": IChildProcesses})
@click.argument("chunk_id")
@click.option("--force", is_flag=True, default=False, help="End a running worker instead of refusing.")
@click.option(
    "--end",
    "end",
    is_flag=True,
    default=False,
    help="End the chunk's open takeover instead of starting a session — the recovery for a stranded one. "
    "The runner resumes driving the chunk's session, and `runner requeue` is no longer refused for a takeover. "
    "Reports nothing open, exiting 0, when none is.",
)
def takeover(
    chunk_id: str,
    force: bool,
    end: bool,
    directory: str,
    runner_url: str | None,
    runner: str | None,
    door: DaemonDoor,
    children: IChildProcesses,
) -> None:
    """Take over a chunk this runner holds: resume its session interactively in this terminal. The runner
    leaves the chunk alone until the session exits, and an interrupted session still ends the takeover.
    Refused when this runner holds no environment for the chunk, a takeover is already open, there is no
    session to resume, a worker is running (unless ``--force``), or its result is still waiting to reach
    the hub."""
    if end and force:
        raise click.UsageError("--end and --force are mutually exclusive: --end starts no session")
    if end:
        _end_open_takeover(chunk_id, door)
        return
    with door("takeover") as daemon:
        resp = daemon.send("post", f"/api/chunks/{chunk_id}/takeovers", json_body={"force": force})
        if (reading := daemon.refusal(resp)) is not None:
            if reading.type in _OPEN_REFUSALS:
                raise click.ClickException(f"takeover: chunk {chunk_id} was not taken over: {reading.message}")
            raise daemon.refused(resp, reading)
        _, answer = daemon.decode_answer(resp, TypeAdapter(TakeoverOpenResponse))
        view = answer
        click.echo(f"taking over chunk {chunk_id} in {view.workdir}: {view.command}")
        try:
            exit_code = children.run_foreground(
                ShellCommand(view.command),
                cwd=view.workdir,
                env=ChildEnv.operator_shell(view.env),
            )
        finally:
            _close_takeover(daemon, chunk_id, view.takeover_id)
    if exit_code != 0:
        raise SystemExit(exit_code)


def _close_takeover(daemon: RunnerDaemon, chunk_id: str, takeover_id: str) -> bool:
    """Close the takeover ``takeover_id``; ``False`` when it was already ended elsewhere."""
    resp = daemon.send("patch", f"/api/chunks/{chunk_id}/takeovers/{takeover_id}")
    if (reading := daemon.refusal(resp)) is None:
        return True
    if reading.type == TAKEOVER_ENDED:
        return False
    if reading.type == TAKEOVER_NOT_FOUND:
        raise click.ClickException(f"takeover: chunk {chunk_id} has no takeover {takeover_id}: {reading.message}")
    raise daemon.refused(resp, reading)


def _end_open_takeover(chunk_id: str, door: DaemonDoor) -> None:
    """Close the chunk's open takeover through the runner's own API; idempotent when none is open."""
    with door("takeover") as daemon:
        _, answer = daemon.decode_answer(daemon.get("/api/takeovers"), TypeAdapter(OpenTakeoverListResponse))
        open_for_chunk = [t for t in answer.items if t.chunk_id == chunk_id]
        if not open_for_chunk:
            click.echo(f"no open takeover for chunk {chunk_id}")
            return
        takeover_id = open_for_chunk[0].takeover_id
        if not _close_takeover(daemon, chunk_id, takeover_id):
            click.echo(f"takeover {takeover_id} on chunk {chunk_id} was already ended elsewhere")
            return
    click.echo(f"ended takeover {takeover_id} on chunk {chunk_id}")
