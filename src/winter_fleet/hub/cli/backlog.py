"""``blizzard hub backlog`` — operator commands over the not-ready backlog."""

from __future__ import annotations

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.placement import MoveCommand, place, placement_of, placement_options
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.cli.views import Listing, urgency_label
from winter_fleet.wire.queue import BacklogPageView, BacklogPeekEntry, BacklogPeekResponse

_PAGE = TypeAdapter(BacklogPageView)
_ORDER = TypeAdapter(BacklogPeekResponse)


class BacklogListing(Listing):
    empty = "backlog is empty"

    def line(self, row: BacklogPeekEntry) -> str:
        marking = f"  [blocked on {row.blocked.prerequisite_chunk_id}]" if row.blocked else ""
        urgency = urgency_label(row.urgency)
        return f"{row.position}  {row.chunk_id}  urgency={urgency}  graph={row.graph_id}{marking}"


@click.group("backlog", cls=GetGroup)
def backlog_group() -> None:
    """Read and reorder the backlog of not-ready chunks.

    Backlog order never makes a chunk runnable: none of these commands promotes or demotes work."""


@backlog_group.command("get", cls=FleetCommand)
@project_option(required_by_hub=False)
def backlog_show(cli: CliContext, project: str | None) -> None:
    """Show the whole backlog, front first, at its whole-list positions."""
    pairs = cli.get_all(
        "/api/backlog",
        "GET /backlog",
        page=_PAGE,
        rows=lambda p: p.entries,
        key="entries",
        params=project_query(project),
    )
    cli.show({"entries": [raw for raw, _ in pairs]}, BacklogListing([entry for _, entry in pairs]))


@backlog_group.command("set", cls=FleetCommand)
@click.argument("chunk_ids", nargs=-1, required=True)
def backlog_set(cli: CliContext, chunk_ids: tuple[str, ...]) -> None:
    """Replace the whole backlog order with CHUNK_IDS, front to back.

    Backlog chunks not named keep their relative order after the named ones. Refused when an
    id is not in the backlog (a ready chunk included) or repeats."""
    resp = cli.put(
        "/api/backlog",
        "PUT /backlog",
        json_body={"chunk_ids": list(chunk_ids)},
    )
    raw, order = cli.decode(resp, _ORDER, "PUT /backlog")
    cli.show_lines(raw, f"backlog order set ({len(order.entries)} not-ready chunk(s))")


@backlog_group.command("move", cls=MoveCommand)
@click.argument("chunk_id")
@placement_options
def backlog_move(
    cli: CliContext,
    chunk_id: str,
    front: bool,
    after: str | None,
    before: str | None,
    between: tuple[str, str] | None,
    gap: tuple[str, str] | None,
) -> None:
    """Move CHUNK_ID to the place one form names in the backlog, whole list counted.

    Name exactly one: --front, --after, --before, --between or --gap.
    No other chunk changes place. Refused when CHUNK_ID or a chunk it is placed against is
    not in the backlog, a ready chunk included."""
    placement = placement_of(front, after, before, between, gap)
    place(cli, "/api/backlog/placement", chunk_id, placement, _ORDER)
