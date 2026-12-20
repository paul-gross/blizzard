"""``blizzard hub egress`` — operator verbs over the fact-egress export."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

import click
from pydantic import TypeAdapter

from winter_fleet.cli.refusal import refusal_of
from winter_fleet.cli.window import InstantTime, since_option, until_option, utc_query_value
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.cli.command import AdminCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.wire.egress import (
    EGRESS_BACKFILL_FAILED,
    EgressBackfillResponse,
    EgressResetResponse,
    EgressStatusResponse,
)

#: A backfill runs inside the request, and a week-long window outlasts the default client timeout.
_BACKFILL_TIMEOUT = 600.0

_STATUS = TypeAdapter(EgressStatusResponse)
_RESET = TypeAdapter(EgressResetResponse)
_BACKFILL = TypeAdapter(EgressBackfillResponse)


@dto
@dataclass(frozen=True)
class StatusView:
    status: EgressStatusResponse

    def lines(self) -> list[str]:
        s = self.status
        if s.state == "off":
            return ["egress: off"]
        if s.state == "rejected":
            return [f"egress: off — {s.rejected_setting}={s.rejected_value!r} is not available"]
        lines = [f"egress: on, writing {s.format} to {s.directory}"]
        if s.rejected_setting is not None:
            lines.append(f"events: off — {s.rejected_setting}={s.rejected_value!r} names no key")
        for dataset in s.datasets:
            cursor = dataset.cursor_at or "none yet"
            lag = "none waiting" if dataset.lag_seconds is None else f"{dataset.lag_seconds:.0f}s"
            lines.append(f"{dataset.name}: cursor {cursor}  lag: {lag}")
        if s.last_pass_at is None:
            lines.append("last pass: none")
        else:
            lines.append(f"last pass: {s.last_pass_at}  ({s.last_pass_dataset}, {s.last_pass_row_count} rows)")
        lines.append(f"last file: {s.last_file or 'none'}")
        if s.last_error_at is None:
            lines.append("last error: none")
        else:
            ongoing = "ongoing" if s.last_error_ongoing else "recovered"
            lines.append(f"last error: {s.last_error_at}  ({ongoing})  {s.last_error_message}")
        free = "unreadable" if s.free_bytes is None else f"{s.free_bytes} bytes"
        lines.append(f"free space: {free}  (min {s.min_free_bytes} bytes)")
        return lines


@click.group("egress")
def egress_group() -> None:
    """Inspect, reset, and backfill the export of the hub's facts."""


@egress_group.command("status", cls=AdminCommand)
def egress_status(cli: CliContext) -> None:
    """Whether the export is on, its directory and format, each dataset's cursor and lag, the last pass and
    file, the last error, and the free space."""
    resp = cli.get("/api/egress/status", "GET /egress/status")
    raw, status = cli.decode(resp, _STATUS, "GET /egress/status")
    cli.show(raw, StatusView(status))


@egress_group.command("reset", cls=AdminCommand)
@click.option("--dataset", required=True, help="The dataset whose cursor moves: steps, invocations or events.")
@click.option(
    "--to",
    "to",
    type=InstantTime(),
    required=True,
    help="The instant the cursor moves to: a bare time is read in the caller's own local time; "
    "a time with Z or an offset is that instant. Not in the future.",
)
def egress_reset(cli: CliContext, dataset: str, to: datetime) -> None:
    """Move one dataset's cursor to --to. Forward skips the window for subsequent live export, but a pass already
    in progress may still write files for it; back repeats it into new files. The move is recorded as an
    egress-cursor-reset event."""
    body = {"dataset": dataset, "to": iso_utc(to.astimezone(UTC))}
    resp = cli.send("post", "/api/egress/reset", json_body=body)
    cli.check(resp, "POST /egress/reset")
    raw, result = cli.decode(resp, _RESET, "POST /egress/reset")
    was = result.from_at or "no cursor yet"
    cli.show_lines(
        raw,
        f"{result.dataset} cursor moved from {was} to {result.to_at}; the window was {result.direction}",
    )


@egress_group.command("backfill", cls=AdminCommand)
@since_option(required=True)
@until_option(required=True)
@click.option(
    "--dataset", default=None, help="Only this dataset: steps, invocations or events. Default: every configured one."
)
@click.option("--dry-run", is_flag=True, default=False, help="Count what would be written; write nothing.")
def egress_backfill(cli: CliContext, since: datetime, until: datetime, dataset: str | None, dry_run: bool) -> None:
    """Write the rows of [since, until) again, as the live export would have, without moving a cursor. The files
    carry backfill in their names, each row lands in its own date's partition, and a loader keeps the copy with the
    latest exported_at. A window over backfill_max_window is refused, not split."""
    body = {"since": utc_query_value(since), "until": utc_query_value(until), "dataset": dataset, "dry_run": dry_run}
    resp = cli.send("post", "/api/egress/backfill", json_body=body, timeout=_BACKFILL_TIMEOUT)
    refusal = refusal_of(resp)
    if refusal.type == EGRESS_BACKFILL_FAILED:
        failure = refusal.members
        datasets = cast(list[dict[str, object]], failure["datasets"])
        placed = ", ".join(f"{c['rows']} {c['dataset']} rows in {c['files']} files" for c in datasets)
        raise click.ClickException(
            f"{refusal.message} ({failure['cause']}; committed {placed or 'nothing'} before it stopped)"
        )
    cli.check(resp, "POST /egress/backfill")
    raw, result = cli.decode(resp, _BACKFILL, "POST /egress/backfill")
    verb = "would write" if dry_run else "wrote"
    lines = [f"{verb} {c.rows} {c.dataset} rows in {c.files} files" for c in result.datasets]
    cli.show_lines(raw, *lines)
