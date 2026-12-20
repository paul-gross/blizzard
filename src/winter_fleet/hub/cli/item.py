"""``blizzard hub item`` — operator verbs over one work item."""

from __future__ import annotations

import click
from pydantic import TypeAdapter

from winter_fleet.cli.refusal import refusal_of
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.inputs import read_body_file
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.cli.views import pointer_label
from winter_fleet.wire.chunk import POINTER_ALREADY_HELD
from winter_fleet.wire.work_source import WorkItemCreateResponse, WorkItemView

_CREATED = TypeAdapter(WorkItemCreateResponse)
_ITEM = TypeAdapter(WorkItemView)


class WorkToken(click.ParamType[tuple[str, str]]):
    """A work-item token as typed (``hub:<n>``, ``<repo>#<n>``), parsed once here at
    the CLI edge into the plain ``(source, ref)`` path segments the wire carries."""

    name = "token"

    def convert(self, value: str, param: click.Parameter | None, ctx: click.Context | None) -> tuple[str, str]:
        for sep in (":", "#"):
            if sep in value:
                source, _, ref = value.partition(sep)
                source, ref = source.strip(), ref.strip()
                if source and ref:
                    return source, ref
        self.fail(
            f"could not resolve {value!r} to a work source and ref (expected <source>:<ref> or <source>#<ref>)",
            param,
            ctx,
        )


_DEFAULT_ITEM_SOURCE = "hub"


@click.group("item")
def item_group() -> None:
    """Author, edit, and withdraw work items at their source."""


@item_group.command("create", cls=FleetCommand)
@click.option("--title", required=True, help="The item's title.")
@click.option("--body-file", "body_file", required=True, help="Path to the item's body, or '-' for stdin.")
@click.option(
    "--priority",
    "priority",
    type=click.Choice(["low", "normal", "high"]),
    default="normal",
    help="Stated priority (default normal).",
)
@click.option(
    "--source",
    "source",
    default=_DEFAULT_ITEM_SOURCE,
    help=f"Work source to author at, by id or slug (default {_DEFAULT_ITEM_SOURCE!r}, the one source with an editor).",
)
@click.option(
    "--urgency",
    "urgency",
    default=None,
    metavar="URGENCY",
    help="The urgency the minted chunk takes, by id or slug (default: the tenant's default urgency).",
)
@project_option(required_by_hub=True)
def item_create(
    cli: CliContext, title: str, body_file: str, priority: str, source: str, urgency: str | None, project: str | None
) -> None:
    """Author a fresh item at SOURCE, minting its resting chunk.

    --body-file may be '-' to read the body from stdin, so an agent can pipe a composed
    spec without shell-quoting a multi-line markdown document."""
    body = read_body_file(body_file)
    resp = cli.send(
        "post",
        f"/api/work-sources/{source}/items",
        json_body={
            "title": title,
            "body": body,
            "stated_priority": priority,
            **({"urgency": urgency} if urgency is not None else {}),
        },
        params=project_query(project) or None,
    )
    refusal = refusal_of(resp)
    if refusal.type == POINTER_ALREADY_HELD:
        conflict = refusal.members
        raise click.ClickException(
            f"pointer {pointer_label(conflict)} already held by chunk {conflict.get('existing_chunk_id')}"
        )
    cli.check(
        resp,
        "POST /work-sources/{source}/items",
    )
    raw, created = cli.decode(resp, _CREATED, "POST /work-sources/{source}/items")
    cli.show_lines(raw, f"created {created.label} → chunk {created.chunk_id}")


@item_group.command("edit", cls=FleetCommand)
@click.argument("token", type=WorkToken())
@click.option("--title", default=None, help="Replace the title.")
@click.option("--body-file", "body_file", default=None, help="Replace the body from a path, or '-' for stdin.")
@click.option(
    "--priority", "priority", type=click.Choice(["low", "normal", "high"]), default=None, help="Replace the priority."
)
def item_edit(
    cli: CliContext, token: tuple[str, str], title: str | None, body_file: str | None, priority: str | None
) -> None:
    """Edit the item at TOKEN (e.g. hub:<n>) in place — only the given fields change."""
    source, ref = token
    json_body: dict[str, object] = {}
    if title is not None:
        json_body["title"] = title
    if body_file is not None:
        json_body["body"] = read_body_file(body_file)
    if priority is not None:
        json_body["stated_priority"] = priority
    resp = cli.patch(
        f"/api/work-sources/{source}/items/{ref}",
        "PATCH /work-sources/{source}/items/{ref}",
        json_body=json_body,
    )
    raw, item = cli.decode(resp, _ITEM, "PATCH /work-sources/{source}/items/{ref}")
    cli.show_lines(raw, f"edited {item.label}")


@item_group.command("delete", cls=FleetCommand)
@click.argument("token", type=WorkToken())
@click.option("--yes", is_flag=True, default=False, help="Skip the confirmation prompt.")
def item_delete(cli: CliContext, token: tuple[str, str], yes: bool) -> None:
    """Withdraw the item at TOKEN (e.g. hub:<n>)."""
    source, ref = token
    if not yes and not click.confirm(f"withdraw {source}:{ref}?"):
        raise click.Abort()
    resp = cli.delete(
        f"/api/work-sources/{source}/items/{ref}",
        "DELETE /work-sources/{source}/items/{ref}",
    )
    raw, item = cli.decode(resp, _ITEM, "DELETE /work-sources/{source}/items/{ref}")
    cli.show_lines(raw, f"withdrew {item.label}")
