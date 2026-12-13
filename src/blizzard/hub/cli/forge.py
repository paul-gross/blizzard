"""Operator verbs over forge records."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

import click
from pydantic import TypeAdapter

from blizzard.cli.get_group import GetGroup
from blizzard.hub.cli.command import FleetCommand
from blizzard.hub.cli.context import CliContext
from blizzard.hub.cli.views import Listing
from blizzard.wire.forge import ForgeDetail, ForgesListView, ForgeSummary

_FORGE = TypeAdapter(ForgeDetail)
_FORGES = TypeAdapter(ForgesListView)

_IF_MATCH = click.option(
    "--if-match", type=int, default=None, help="Refuse the change unless the forge is still at this revision."
)

#: Each clearable field's ``--clear`` name and its wire key.
_CLEARABLE = {"attempt-timeout": "attempt_timeout_seconds", "retry-delays": "retry_delays_seconds"}


#: The number spelling every client of the hub accepts: a plain decimal, no digit separators or base prefixes.
_DECIMAL = re.compile(r"\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*", re.ASCII)


def _finite(text: str) -> float:
    """``text`` as a finite number of seconds; ``inf`` and ``nan`` have no JSON form to send."""
    value = float(text) if _DECIMAL.fullmatch(text) else math.nan
    if not math.isfinite(value):
        raise ValueError(text)
    return value


class Seconds(click.ParamType[float]):
    """A finite number of seconds."""

    name = "float"

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> float:
        try:
            return _finite(str(value))
        except ValueError:
            self.fail(f"{value!r} is not a valid float.", param, ctx)


class RetryDelays(click.ParamType[list[float]]):
    """Retry waits as text: ``none`` for no retry, else comma-separated seconds (``1,3``)."""

    name = "list"

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> list[float]:
        text = str(value).strip()
        if text.lower() == "none":
            return []
        try:
            return [_finite(part) for part in text.split(",")]
        except ValueError:
            self.fail(f"{value!r} is not 'none' or comma-separated seconds such as 1,3", param, ctx)


_ATTEMPT_TIMEOUT = click.option(
    "--attempt-timeout",
    "attempt_timeout",
    type=Seconds(),
    default=None,
    help="Seconds each connect, send, read, or pool wait of a forge call may take (default: the hub's, 30).",
)
_RETRY_DELAYS = click.option(
    "--retry-delays",
    "retry_delays",
    type=RetryDelays(),
    default=None,
    help=(
        "Seconds to wait before each re-attempt at an unavailable forge, comma-separated, or 'none' for no retry "
        "(default: the hub's, 1,3)."
    ),
)


def _timing(attempt_timeout: float | None, retry_delays: list[float] | None) -> dict[str, Any]:
    """The call-timing fields given, by wire key."""
    given = {"attempt_timeout_seconds": attempt_timeout, "retry_delays_seconds": retry_delays}
    return {k: v for k, v in given.items() if v is not None}


#: The hub's call timing for a forge that leaves a field unset, shown beside ``default``.
SHOWN_DEFAULT_ATTEMPT_TIMEOUT = 30.0
SHOWN_DEFAULT_RETRY_DELAYS = (1.0, 3.0)


def _delays(delays: Sequence[float]) -> str:
    return ",".join(f"{d:g}" for d in delays) or "none"


def _timing_line(row: ForgeSummary) -> str:
    """The forge's call timing, ``default (VALUE)`` for a field it leaves to the hub."""
    if row.attempt_timeout_seconds is None:
        timeout = f"default ({SHOWN_DEFAULT_ATTEMPT_TIMEOUT:g})"
    else:
        timeout = f"{row.attempt_timeout_seconds:g}"
    if row.retry_delays_seconds is None:
        delays = f"default ({_delays(SHOWN_DEFAULT_RETRY_DELAYS)})"
    else:
        delays = _delays(row.retry_delays_seconds)
    return f"attempt_timeout_seconds {timeout}  retry_delays_seconds {delays}"


def _state(row: ForgeSummary) -> str:
    return "retired" if row.retired else "enabled"


class ForgeListing(Listing):
    empty = "no forges yet"

    def line(self, row: ForgeSummary) -> str:
        return f"{row.slug}  {row.name}  {row.forge_id}  r{row.revision}  {_state(row)}  {row.api_base}"


@click.group("forge", cls=GetGroup)
def forge_group() -> None:
    """Create, list, get, edit, retire and enable forges."""


@forge_group.command("create", cls=FleetCommand)
@click.argument("slug")
@click.option("--name", default=None, help="The forge's display name (default: SLUG).")
@click.option("--kind", required=True, help="The forge kind (github).")
@click.option("--api-base", required=True, help="The forge's HTTP API origin.")
@click.option("--web-base", default=None, help="The forge's web origin (default: derived from its API origin).")
@_ATTEMPT_TIMEOUT
@_RETRY_DELAYS
@click.option(
    "--rate-reserve-watching",
    type=int,
    default=None,
    help="Percent of the rate limit held back from watching callers (default: 20).",
)
@click.option(
    "--rate-reserve-sweeping",
    type=int,
    default=None,
    help="Percent of the rate limit held back from sweeping callers (default: 40).",
)
def forge_create(
    cli: CliContext,
    slug: str,
    name: str | None,
    kind: str,
    api_base: str,
    web_base: str | None,
    rate_reserve_watching: int | None,
    rate_reserve_sweeping: int | None,
    attempt_timeout: float | None,
    retry_delays: list[float] | None,
) -> None:
    """Add forge SLUG at revision 1."""
    body = {
        "slug": slug,
        "name": name,
        "kind": kind,
        "api_base": api_base,
        "web_base": web_base,
        "rate_reserve_watching_pct": rate_reserve_watching,
        "rate_reserve_sweeping_pct": rate_reserve_sweeping,
        **_timing(attempt_timeout, retry_delays),
    }
    resp = cli.post("/api/forges", "POST /forges", json_body=body, door=True)
    raw, row = cli.decode(resp, _FORGE, "POST /forges")
    cli.show_lines(raw, f"forge {row.slug} created at revision 1 — id {row.forge_id}")


@forge_group.command("list", cls=FleetCommand)
@click.option("--include-retired", is_flag=True, help="Also list retired forges.")
def forge_list(cli: CliContext, include_retired: bool) -> None:
    """List forges by slug with their id, revision, state and API origin."""
    params = {"include_retired": "true"} if include_retired else None
    raw, listing, _ = cli.decode_rows(
        "/api/forges", "GET /forges", page=_FORGES, rows=lambda page: page.forges, key="forges", params=params
    )
    cli.show(raw["forges"], ForgeListing(listing.forges))


@forge_group.command("get", cls=FleetCommand)
@click.argument("forge")
def forge_show(cli: CliContext, forge: str) -> None:
    """Show FORGE by id, current slug or former slug, with the capabilities it offers, its linked records and each rate
    budget's last reading."""
    raw, row = cli.decode(cli.get(f"/api/forges/{forge}", "GET /forges/{forge}"), _FORGE, "GET /forges/{forge}")
    cli.show_lines(
        raw,
        f"{row.slug}  {row.name}  revision {row.revision}  {_state(row)}",
        f"id {row.forge_id}  kind {row.kind}",
        f"api_base {row.api_base}  web_base {row.web_base}  web_origin {row.web_origin}",
        _timing_line(row),
        f"created {row.created_at} by {row.created_by}",
        f"offers {', '.join(row.offered) or '-'}",
        *(f"repository {r.label}  {r.key}" for r in row.repositories),
        *(f"work source {s.label}  {s.key}" for s in row.work_sources),
        *(
            f"budget {b.secret_name or '(anonymous)'}  {b.bucket}  {b.remaining}/{b.limit}  resets {b.reset}"
            for b in row.budgets
        ),
    )


@forge_group.command("edit", cls=FleetCommand)
@click.argument("forge")
@click.option("--slug", default=None, help="The new slug; the former one keeps resolving until claimed.")
@click.option("--name", default=None, help="The new display name.")
@click.option("--api-base", default=None, help="The new API origin.")
@click.option("--web-base", default=None, help="The new web origin.")
@click.option("--clear-web-base", is_flag=True, help="Derive the web origin from the API origin.")
@click.option(
    "--rate-reserve-watching",
    type=int,
    default=None,
    help="Percent of the rate limit held back from watching callers (20 when unset).",
)
@click.option(
    "--rate-reserve-sweeping",
    type=int,
    default=None,
    help="Percent of the rate limit held back from sweeping callers (40 when unset).",
)
@click.option("--clear-rate-reserve-watching", is_flag=True, help="Return the watching reserve to its default.")
@click.option("--clear-rate-reserve-sweeping", is_flag=True, help="Return the sweeping reserve to its default.")
@_ATTEMPT_TIMEOUT
@_RETRY_DELAYS
@click.option(
    "--clear",
    "clear",
    multiple=True,
    type=click.Choice(list(_CLEARABLE)),
    help="Clear a field back to its default; repeatable.",
)
@_IF_MATCH
def forge_edit(
    cli: CliContext,
    forge: str,
    slug: str | None,
    name: str | None,
    api_base: str | None,
    web_base: str | None,
    clear_web_base: bool,
    rate_reserve_watching: int | None,
    rate_reserve_sweeping: int | None,
    clear_rate_reserve_watching: bool,
    clear_rate_reserve_sweeping: bool,
    attempt_timeout: float | None,
    retry_delays: list[float] | None,
    clear: tuple[str, ...],
    if_match: int | None,
) -> None:
    """Change only the stated fields of FORGE; a no-op keeps its revision. Refused when a field is given both a value
    and its clear."""
    stated = (
        ("web_base", "web-base", web_base, clear_web_base),
        ("rate_reserve_watching_pct", "rate-reserve-watching", rate_reserve_watching, clear_rate_reserve_watching),
        ("rate_reserve_sweeping_pct", "rate-reserve-sweeping", rate_reserve_sweeping, clear_rate_reserve_sweeping),
    )
    for _, option, value, cleared in stated:
        if value is not None and cleared:
            raise click.UsageError(f"choose either --{option} or --clear-{option}")
    body: dict[str, Any] = {
        **{k: v for k, v in {"slug": slug, "name": name, "api_base": api_base}.items() if v is not None},
        **_timing(attempt_timeout, retry_delays),
    }
    for field, _, value, cleared in stated:
        if cleared or value is not None:
            body[field] = value
    given = set(body)
    for field in clear:
        key = _CLEARABLE[field]
        if key in given:
            raise click.UsageError(f"--{field} and --clear {field} contradict each other")
        body[key] = None
    if not body:
        raise click.UsageError("nothing to change — give a field to set or --clear")
    resp = cli.patch(
        f"/api/forges/{forge}",
        "PATCH /forges/{forge}",
        json_body=body,
        if_match=if_match,
        door=True,
    )
    raw, row = cli.decode(resp, _FORGE, "PATCH /forges/{forge}")
    cli.show_lines(raw, f"forge {row.slug} is at revision {row.revision}")


@forge_group.command("retire", cls=FleetCommand)
@click.argument("forge")
@_IF_MATCH
def forge_retire(cli: CliContext, forge: str, if_match: int | None) -> None:
    """Retire FORGE, refusing while an enabled record names it."""
    _lifecycle(cli, forge, "retire", if_match)


@forge_group.command("enable", cls=FleetCommand)
@click.argument("forge")
@_IF_MATCH
def forge_enable(cli: CliContext, forge: str, if_match: int | None) -> None:
    """Re-enable FORGE."""
    _lifecycle(cli, forge, "enable", if_match)


def _lifecycle(cli: CliContext, forge: str, verb: str, if_match: int | None) -> None:
    operation = f"POST /forges/{{forge}}/{verb}"
    resp = cli.post(f"/api/forges/{forge}/{verb}", operation, if_match=if_match, door=True)
    raw, row = cli.decode(resp, _FORGE, operation)
    cli.show_lines(raw, f"forge {row.slug} is now {_state(row)} at revision {row.revision}")
