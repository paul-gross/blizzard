"""``blizzard hub source`` — operator verbs over work-source records."""

from __future__ import annotations

from typing import Any

import click
from pydantic import TypeAdapter

from blizzard.cli.get_group import GetGroup
from blizzard.hub.cli.command import FleetCommand
from blizzard.hub.cli.context import CliContext
from blizzard.hub.cli.inputs import finite_seconds
from blizzard.hub.cli.views import Listing
from blizzard.wire.work_source import WorkSourcesListView, WorkSourceSummary

_SOURCE = TypeAdapter(WorkSourceSummary)
_SOURCES = TypeAdapter(WorkSourcesListView)

_IF_MATCH = click.option(
    "--if-match",
    "if_match",
    type=int,
    default=None,
    help="Refuse the change unless the source is still at this revision.",
)
#: Each field ``--clear`` names, by the request field it clears.
_CLEARS = {"held-for": "held_for_seconds", "timeout": "timeout_seconds"}
_HOLD = click.option(
    "--held-for",
    "held_for",
    type=click.IntRange(min=0),
    default=None,
    metavar="SECONDS",
    help="How long a read work item is reused before the source is asked again, in seconds; 0 holds nothing.",
)


class PositiveSeconds(click.ParamType[float]):
    """A finite number of seconds above zero."""

    name = "float"

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> float:
        try:
            seconds = finite_seconds(str(value))
        except ValueError:
            self.fail(f"{value!r} is not a valid float.", param, ctx)
        if seconds <= 0:
            self.fail(f"{value!r} is not above 0 seconds.", param, ctx)
        return seconds


_TIMEOUT = click.option(
    "--timeout",
    "timeout",
    type=PositiveSeconds(),
    default=None,
    metavar="SECONDS",
    help="How long one request to the source may take, in seconds.",
)


def _reads(held_for: int | None, timeout: float | None) -> dict[str, Any]:
    """The hold and timeout fields given, by request field."""
    given = (("held_for_seconds", held_for), ("timeout_seconds", timeout))
    return {k: v for k, v in given if v is not None}


def _state(row: WorkSourceSummary) -> str:
    if row.built_in:
        return "built-in"
    return "retired" if row.retired else "enabled"


class SourceListing(Listing):
    empty = "no work sources yet"

    def line(self, row: WorkSourceSummary) -> str:
        if row.built_in:
            return f"{row.name}  built-in"
        return (
            f"{row.slug}  {row.name}  {row.work_source_id}  r{row.revision}  {_state(row)}  "
            f"{row.provider}  {row.locator}"
        )


@click.group("source", cls=GetGroup)
def source_group() -> None:
    """Manage the tenant's work sources, where work items come from."""


@source_group.command("create", cls=FleetCommand)
@click.argument("slug")
@click.option("--name", default=None, help="The source's display name; its slug when omitted.")
@click.option("--provider", required=True, help="The provider the source reads items from, e.g. github.")
@click.option("--locator", required=True, help="Where the items live; for github, owner/name.")
@click.option("--credential", "credential", default=None, help="The credential the source acts with, by id or slug.")
@click.option("--forge", "forge", default=None, help="The forge the source reads from, by id or slug.")
@click.option(
    "--annotate/--no-annotate", "annotate", default=False, help="Whether the hub annotates items on the forge."
)
@_HOLD
@_TIMEOUT
def source_create(
    cli: CliContext,
    slug: str,
    name: str | None,
    provider: str,
    locator: str,
    credential: str | None,
    forge: str | None,
    annotate: bool,
    held_for: int | None,
    timeout: float | None,
) -> None:
    """Add work source SLUG at revision 1, named NAME, else its slug, on the forge --forge names, acting with the
    credential --credential names.

    Refused when no --forge names the forge or no --credential the credential, when SLUG is another source's current
    slug or ``hub`` (the built-in source's), when the provider and locator are already taken — a retired source keeps
    its claim — or when the credential is unknown, retired or of another forge. The hub reads the record on its next
    use of the source."""
    body: dict[str, Any] = {"slug": slug, "provider": provider, "locator": locator, "annotate": annotate}
    body.update({k: v for k, v in (("name", name), ("forge", forge), ("credential", credential)) if v is not None})
    body.update(_reads(held_for, timeout))
    resp = cli.post("/api/work-sources", "POST /work-sources", json_body=body, door=True)
    raw, out = cli.decode(resp, _SOURCE, "POST /work-sources")
    cli.show_lines(raw, f"work source {out.slug} created at revision 1 — id {out.work_source_id}")


@source_group.command("list", cls=FleetCommand)
@click.option("--include-retired", "include_retired", is_flag=True, default=False, help="Also list retired sources.")
def source_list(cli: CliContext, include_retired: bool) -> None:
    """List the built-in hub source and every work source — slug, name, id, revision, state, provider, locator."""
    params = {"include_retired": "true"} if include_retired else None
    raw, listing, _ = cli.decode_rows(
        "/api/work-sources",
        "GET /work-sources",
        page=_SOURCES,
        rows=lambda page: page.sources,
        key="sources",
        params=params,
    )
    cli.show(raw["sources"], SourceListing(listing.sources))


@source_group.command("get", cls=FleetCommand)
@click.argument("source")
def source_show(cli: CliContext, source: str) -> None:
    """Show SOURCE — named by its id, its slug, or a slug it has left — with its fields, revision, and who created it
    and when."""
    resp = cli.get(f"/api/work-sources/{source}", "GET /work-sources/{source}")
    raw, body = cli.decode(resp, _SOURCE, "GET /work-sources/{source}")
    if body.built_in:
        cli.show_lines(raw, f"{body.name}  built-in  annotate={str(body.annotate).lower()}")
        return
    cli.show_lines(
        raw,
        f"{body.slug}  {body.name}  revision {body.revision}  {_state(body)}",
        f"id {body.work_source_id}",
        f"provider {body.provider}  locator {body.locator}",
        f"forge {body.forge_slug}  credential {body.credential_slug or '-'}",
        f"annotate {str(body.annotate).lower()}{_read_terms(body)}",
        f"created {body.created_at} by {body.created_by}",
    )


@source_group.command("edit", cls=FleetCommand)
@click.argument("source")
@click.option("--slug", default=None, help="The new slug; the one it leaves keeps naming the source.")
@click.option("--name", default=None, help="The new display name.")
@click.option("--provider", default=None, help="The new provider.")
@click.option("--locator", default=None, help="The new locator.")
@click.option("--credential", "credential", default=None, help="The credential to act with, by id or slug.")
@click.option("--forge", "forge", default=None, help="The forge to move the source to, by id or slug.")
@click.option("--annotate/--no-annotate", "annotate", default=None, help="Turn forge annotation on or off.")
@_HOLD
@_TIMEOUT
@click.option(
    "--clear",
    "clear",
    multiple=True,
    type=click.Choice(list(_CLEARS)),
    help="Clear a field; repeatable. Clearing held-for or timeout sets it back to its default.",
)
@_IF_MATCH
def source_edit(
    cli: CliContext,
    source: str,
    slug: str | None,
    name: str | None,
    provider: str | None,
    locator: str | None,
    credential: str | None,
    forge: str | None,
    annotate: bool | None,
    held_for: int | None,
    timeout: float | None,
    clear: tuple[str, ...],
    if_match: int | None,
) -> None:
    """Change only the fields given on SOURCE; every other field keeps its value.

    A slug the source leaves keeps naming it until another source takes it. A change that leaves every field as it is
    writes nothing and keeps the revision. Refused when the new slug is another source's or ``hub``, when --if-match
    names a stale revision, and for the built-in hub source."""
    given = {
        "slug": slug,
        "name": name,
        "provider": provider,
        "locator": locator,
        "credential": credential,
        "forge": forge,
    }
    body: dict[str, Any] = {k: v for k, v in given.items() if v is not None}
    if annotate is not None:
        body["annotate"] = annotate
    body.update(_reads(held_for, timeout))
    for field in clear:
        key = _CLEARS[field]
        if key in body:
            raise click.UsageError(f"--{field} and --clear {field} contradict each other")
        body[key] = None
    if not body:
        raise click.UsageError("nothing to change — give a field to set")
    resp = cli.patch(
        f"/api/work-sources/{source}",
        "PATCH /work-sources/{source}",
        json_body=body,
        if_match=if_match,
        door=True,
    )
    raw, out = cli.decode(resp, _SOURCE, "PATCH /work-sources/{source}")
    cli.show_lines(raw, f"work source {out.slug} is at revision {out.revision}")


@source_group.command("retire", cls=FleetCommand)
@click.argument("source")
@_IF_MATCH
def source_retire(cli: CliContext, source: str, if_match: int | None) -> None:
    """Retire SOURCE: it leaves the default list and keeps its provider and locator, so no other source takes them."""
    _set_lifecycle(cli, source, "retire", if_match)


@source_group.command("enable", cls=FleetCommand)
@click.argument("source")
@_IF_MATCH
def source_enable(cli: CliContext, source: str, if_match: int | None) -> None:
    """Re-enable a retired SOURCE. Refused while its credential's secret is retired."""
    _set_lifecycle(cli, source, "enable", if_match)


def _read_terms(body: WorkSourceSummary) -> str:
    """The hold and timeout the source sets, each left out when unset."""
    held = "" if body.held_for_seconds is None else f"  held for {body.held_for_seconds}s"
    timeout = "" if body.timeout_seconds is None else f"  timeout {body.timeout_seconds:g}s"
    return held + timeout


def _set_lifecycle(cli: CliContext, source: str, verb: str, if_match: int | None) -> None:
    operation = f"POST /work-sources/{{source}}/{verb}"
    resp = cli.post(f"/api/work-sources/{source}/{verb}", operation, if_match=if_match, door=True)
    raw, body = cli.decode(resp, _SOURCE, operation)
    cli.show_lines(raw, f"work source {body.slug} is now {_state(body)} at revision {body.revision}")
