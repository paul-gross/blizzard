"""``blizzard hub queue`` — operator commands over the ready queue."""

from __future__ import annotations

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.placement import MoveCommand, place, placement_of, placement_options
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.cli.views import Listing, urgency_label
from winter_fleet.wire.queue import QueuePageView, QueuePeekEntry, QueuePeekResponse

_PAGE = TypeAdapter(QueuePageView)
_ORDER = TypeAdapter(QueuePeekResponse)


class QueueListing(Listing):
    empty = "queue is empty"

    def line(self, row: QueuePeekEntry) -> str:
        marking = f"  [blocked on {row.blocked.prerequisite_chunk_id}]" if row.blocked else ""
        urgency = urgency_label(row.urgency)
        return f"{row.position}  {row.chunk_id}  urgency={urgency}  graph={row.graph_id}{marking}"


@click.group("queue", cls=GetGroup)
def queue_group() -> None:
    """Read and reorder the queue of ready chunks runners claim from."""


@queue_group.command("get", cls=FleetCommand)
@project_option(required_by_hub=False)
def queue_show(cli: CliContext, project: str | None) -> None:
    """Show the whole ready queue, front first."""
    pairs = cli.get_all(
        "/api/queue", "GET /queue", page=_PAGE, rows=lambda p: p.entries, key="entries", params=project_query(project)
    )
    cli.show({"entries": [raw for raw, _ in pairs]}, QueueListing([entry for _, entry in pairs]))


@queue_group.command("set", cls=FleetCommand)
@click.argument("chunk_ids", nargs=-1, required=True)
def queue_set(cli: CliContext, chunk_ids: tuple[str, ...]) -> None:
    """Replace the whole ready-queue order with CHUNK_IDS, front to back.

    Ready chunks not named keep their relative order after the named ones. Refused when an
    id is not ready (a backlog chunk included) or repeats."""
    resp = cli.put(
        "/api/queue",
        "PUT /queue",
        json_body={"chunk_ids": list(chunk_ids)},
    )
    raw, order = cli.decode(resp, _ORDER, "PUT /queue")
    cli.show_lines(raw, f"queue order set ({len(order.entries)} ready chunk(s))")


@queue_group.command("move", cls=MoveCommand)
@click.argument("chunk_id")
@placement_options
def queue_move(
    cli: CliContext,
    chunk_id: str,
    front: bool,
    after: str | None,
    before: str | None,
    between: tuple[str, str] | None,
    gap: tuple[str, str] | None,
) -> None:
    """Move CHUNK_ID to the place one form names in the ready queue, whole list counted.

    Name exactly one: --front, --after, --before, --between or --gap.
    No other chunk changes place. Refused when CHUNK_ID or a chunk it is placed against is
    not ready, a backlog chunk included."""
    placement = placement_of(front, after, before, between, gap)
    place(cli, "/api/queue/placement", chunk_id, placement, _ORDER)
