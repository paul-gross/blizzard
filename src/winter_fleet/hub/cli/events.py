"""``blizzard hub events`` — read the operational event feed, every ``/api/events`` filter as a flag."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime

import click
from pydantic import TypeAdapter

from winter_fleet.cli.window import since_option, until_option, utc_query_value
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.roles import collaborator
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.cli.views import Listing
from winter_fleet.wire.events import EventsResponse, EventView

_EVENTS = TypeAdapter(EventsResponse)


@collaborator
@dataclass(frozen=True)
class FeedListing(Listing):
    rows: Sequence[EventView]
    #: The cursor of the next, older page; ``None`` on the last.
    next_cursor: str | None = None

    empty = "no events"

    def lines(self) -> Iterator[str]:
        yield from super().lines()
        if self.next_cursor is not None:
            yield f"next cursor: {self.next_cursor}"

    def line(self, row: EventView) -> str:
        runner = f" runner={row.runner_id}" if row.runner_id else ""
        chunk = f" chunk={row.chunk_id}" if row.chunk_id else ""
        node = f" node={row.node_name}" if row.node_name else ""
        # An escalation row carries its explanation as `detail.detail`; other rows' payloads stay JSON-only.
        explained = row.detail.get("detail") if row.detail is not None else None
        why = f" ({explained})" if isinstance(explained, str) and explained else ""
        return f"{row.recorded_at}  {row.severity!s:<8} {row.kind}{runner}{chunk}{node}  {row.message}{why}"


@click.command("events", cls=FleetCommand)
@click.option(
    "--severity",
    type=click.Choice([severity.value for severity in EventLogSeverity]),
    default=None,
    help="Only this severity.",
)
@click.option("--runner", "runner_id", default=None, help="Only events from this runner.")
@click.option("--chunk", "chunk_id", default=None, help="Only events about this chunk.")
@since_option()
@until_option()
@click.option("--kind", default=None, help="Only events of this exact kind; needs-human reads only the escalations.")
@click.option("--limit", type=click.IntRange(1, 1000), default=None, help="Rows per page (1-1000, default 200).")
@click.option("--cursor", default=None, help="Resume from a prior page's next cursor; one call reads one page.")
@click.option("--all", "read_all", is_flag=True, default=False, help="Read every page, newest first.")
@project_option(required_by_hub=False)
def events(
    cli: CliContext,
    severity: str | None,
    runner_id: str | None,
    chunk_id: str | None,
    since: datetime | None,
    until: datetime | None,
    kind: str | None,
    limit: int | None,
    cursor: str | None,
    read_all: bool,
    project: str | None,
) -> None:
    """Read the operational event feed — the event log unified with open escalations,
    newest first. ``--json`` prints the raw response, ``detail`` included.

    One call reads one page, 200 rows unless ``--limit`` says otherwise; a page that has more
    prints its next cursor for ``--cursor``. ``--all`` reads every page instead."""
    if read_all and cursor is not None:
        raise click.UsageError("--all is incompatible with --cursor")
    if read_all and limit is not None:
        raise click.UsageError("--all is incompatible with --limit")
    named = {
        "severity": severity,
        "runner_id": runner_id,
        "chunk_id": chunk_id,
        "since": utc_query_value(since),
        "until": utc_query_value(until),
        "kind": kind,
        "cursor": cursor,
        "limit": str(limit) if limit is not None else None,
    }
    params = {k: v for k, v in named.items() if v is not None} | project_query(project)
    if read_all:
        pairs = cli.get_all(
            "/api/events", "GET /events", page=_EVENTS, rows=lambda p: p.events, key="events", params=params
        )
        cli.show([raw for raw, _ in pairs], FeedListing([row for _, row in pairs]))
        return
    raw, body = cli.decode(cli.get("/api/events", "GET /events", params=params), _EVENTS, "GET /events")
    cli.show(raw, FeedListing(body.events, body.next_cursor))
