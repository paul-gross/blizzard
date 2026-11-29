"""``blizzard runner transcript`` — the group, and the ``list`` and ``get`` verbs that read a running host through
its local API. ``reship`` and ``backfill`` load from :mod:`blizzard.runner.cli.transcript_local` only when selected."""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import Any

import click
from pydantic import TypeAdapter

from blizzard.cli.get_group import GetGroup
from blizzard.cli.lazy_group import LazyGroup
from blizzard.cli.transcript_render import SegmentContentLines, SegmentIndexLines
from blizzard.runner.cli.daemon import DaemonDoor, runner_option
from blizzard.runner.cli.daemon_command import ContainerDaemonCommand
from blizzard.runner.cli.env import DEFAULT_DIR, ENV_LOCAL_API_URL, ENV_RUNNER_DIR
from blizzard.wire.transcript_segment import TranscriptSegmentContentView, TranscriptSegmentIndexView

_SEGMENTS = TypeAdapter(TranscriptSegmentIndexView)
_SEGMENT = TypeAdapter(TranscriptSegmentContentView)


_LOCAL = "blizzard.runner.cli.transcript_local"
#: click's unknown-verb error, which suggests close names; ``None`` below click 8.4, which has neither.
_NO_SUCH_COMMAND: Any = getattr(click.exceptions, "NoSuchCommand", None)


class _TranscriptGroup(LazyGroup, GetGroup):
    """A read-one group whose local verbs load on demand."""

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        try:
            return super().resolve_command(ctx, args)
        except click.UsageError as exc:
            if _NO_SUCH_COMMAND is None or not isinstance(exc, _NO_SUCH_COMMAND):
                raise
            # click suggests from the registered commands, which leaves out the lazy ones.
            name = vars(exc)["command_name"]
            raise _NO_SUCH_COMMAND(name, possibilities=self.list_commands(ctx), ctx=ctx) from None


@click.group(
    "transcript",
    cls=_TranscriptGroup,
    lazy={"reship": f"{_LOCAL}:transcript_reship", "backfill": f"{_LOCAL}:transcript_backfill"},
)
def transcript_group() -> None:
    """Operator: read this runner's recorded transcripts, and maintain its own transcript lane."""


def _daemon_options(command: Any) -> Any:
    command = runner_option(command)
    command = click.option(
        "--runner-url",
        "runner_url",
        default=None,
        envvar=ENV_LOCAL_API_URL,
        help="Runner local API over TCP (overrides $BZ_RUNNER_URL).",
    )(command)
    return click.option(
        "--dir",
        "directory",
        default=DEFAULT_DIR,
        envvar=ENV_RUNNER_DIR,
        help="Runner runtime directory (overrides $BZ_RUNNER_DIR).",
    )(command)


def _show(body: Any, as_json: bool, view: SegmentIndexLines | SegmentContentLines) -> None:
    if as_json:
        click.echo(json.dumps(body, indent=2))
        return
    for line in view.lines():
        click.echo(line)


@transcript_group.command("list", cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.argument("chunk_id")
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the response body as JSON.")
@_daemon_options
def transcript_list(
    chunk_id: str, as_json: bool, directory: str, runner_url: str | None, runner: str | None, door: DaemonDoor
) -> None:
    """List the transcript segments this runner holds for CHUNK_ID — id, node, epoch, turn range, whether it is
    closed or cut short, and size.

    Reads the running runner, so the host must be up. A chunk this runner never ran lists none. Pass a segment id to
    `transcript get` to read it."""
    with door("transcript list") as daemon:
        raw, body = daemon.decode_answer(daemon.get(f"/api/chunks/{chunk_id}/transcripts"), _SEGMENTS)
    _show(raw, as_json, SegmentIndexLines(body))


@transcript_group.command("get", cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.argument("chunk_id")
@click.argument("segment_id")
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the response body as JSON.")
@_daemon_options
def transcript_get(
    chunk_id: str,
    segment_id: str,
    as_json: bool,
    directory: str,
    runner_url: str | None,
    runner: str | None,
    door: DaemonDoor,
) -> None:
    """Show SEGMENT_ID of CHUNK_ID as this runner holds it, turn by turn: each turn's time and kind, a tool turn's
    name, input and output, a subagent's turns indented under the call that spawned it.

    Reads the running runner, so the host must be up. Refused when the harness that recorded the segment is not
    installed here."""
    with door("transcript get") as daemon:
        resp = daemon.send("get", f"/api/chunks/{chunk_id}/transcripts/{segment_id}")
    if resp.status_code == HTTPStatus.NOT_FOUND:
        raise click.ClickException(f"this runner holds no segment {segment_id} for chunk {chunk_id}")
    if resp.status_code == HTTPStatus.SERVICE_UNAVAILABLE:
        raise click.ClickException(
            f"segment {segment_id} cannot be read here: {resp.json().get('detail', 'unavailable')}"
        )
    resp.raise_for_status()
    raw, body = daemon.decode_answer(resp, _SEGMENT)
    _show(raw, as_json, SegmentContentLines(body))
