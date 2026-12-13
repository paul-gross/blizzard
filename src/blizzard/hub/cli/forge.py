"""Operator verbs over forge records."""

from __future__ import annotations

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
    if_match: int | None,
) -> None:
    """Change only the stated fields of FORGE; a no-op keeps its revision."""
    stated = (
        ("web_base", "web-base", web_base, clear_web_base),
        ("rate_reserve_watching_pct", "rate-reserve-watching", rate_reserve_watching, clear_rate_reserve_watching),
        ("rate_reserve_sweeping_pct", "rate-reserve-sweeping", rate_reserve_sweeping, clear_rate_reserve_sweeping),
    )
    for _, option, value, clear in stated:
        if value is not None and clear:
            raise click.UsageError(f"choose either --{option} or --clear-{option}")
    body: dict[str, str | int | None] = {
        k: v for k, v in {"slug": slug, "name": name, "api_base": api_base}.items() if v is not None
    }
    for field, _, value, clear in stated:
        if clear or value is not None:
            body[field] = value
    if not body:
        raise click.UsageError("nothing to change — give a field to set")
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
