"""``blizzard hub tenant`` — a hub administrator's verbs over the hub's tenants."""

from __future__ import annotations

from http import HTTPStatus

import click
from pydantic import TypeAdapter

from winter_fleet.hub.cli.command import AdminCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.views import Listing
from winter_fleet.wire.tenant import TenantDeletionResponse, TenantView

_TENANT = TypeAdapter(TenantView)
_TENANTS = TypeAdapter(list[TenantView])
_DELETION = TypeAdapter(TenantDeletionResponse)


class TenantListing(Listing):
    empty = "no tenants"

    def line(self, row: TenantView) -> str:
        if row.state == "deleting":
            return f"{row.tenant_id}  {row.name}  deleting since {row.closed_at or '-'}"
        return f"{row.tenant_id}  {row.name}  open  created_at={row.created_at}  by {row.created_by}"


@click.group("tenant")
def tenant_group() -> None:
    """Manage the hub's tenants; a hub administrator's commands."""


@tenant_group.command("create", cls=AdminCommand)
@click.argument("name")
@click.option("--admin", "admin_user_id", default=None, metavar="USER_ID", help="Grant this user the admin role in it.")
def tenant_create(cli: CliContext, name: str, admin_user_id: str | None) -> None:
    """Create a tenant named NAME — its packaged graphs minted — usable the moment this answers. A name is a label: it
    is never refused for being taken, so the printed tenant id is what later verbs name it by."""
    resp = cli.post(
        "/api/admin/tenants",
        "POST /admin/tenants",
        json_body={"name": name, "admin_user_id": admin_user_id},
        door=True,
    )
    raw, tenant = cli.decode(resp, _TENANT, "POST /admin/tenants")
    admin = f" — {admin_user_id} is its admin" if admin_user_id else ""
    cli.show_lines(raw, f"created tenant {tenant.tenant_id}  {tenant.name}{admin}")


@tenant_group.command("list", cls=AdminCommand)
def tenant_list(cli: CliContext) -> None:
    """Every tenant the hub holds, oldest first: open ones, and those whose deletion is underway with when it began."""
    raw, rows = cli.decode(cli.get("/api/admin/tenants", "GET /admin/tenants"), _TENANTS, "GET /admin/tenants")
    cli.show(raw, TenantListing(rows))


@tenant_group.command("rename", cls=AdminCommand)
@click.argument("tenant_id")
@click.argument("name")
def tenant_rename(cli: CliContext, tenant_id: str, name: str) -> None:
    """Rename the open tenant TENANT_ID to NAME; its id does not change."""
    resp = cli.patch(
        f"/api/admin/tenants/{tenant_id}",
        "PATCH /admin/tenants/{id}",
        json_body={"name": name},
    )
    raw, tenant = cli.decode(resp, _TENANT, "PATCH /admin/tenants/{id}")
    cli.show_lines(raw, f"tenant {tenant.tenant_id} is now named {tenant.name}")


@tenant_group.command("delete", cls=AdminCommand)
@click.argument("tenant_id")
@click.option("--yes", is_flag=True, default=False, help="Skip the confirmation prompt.")
def tenant_delete(cli: CliContext, tenant_id: str, yes: bool) -> None:
    """Delete TENANT_ID and every row it holds; it cannot be undone. The hub closes the tenant at once, so its people
    and runners lose it, and removes its rows: a small tenant within this call, a large one in the background — watch
    it with 'tenant list'. Asking again while a deletion is underway changes nothing. The hub's only open tenant is
    refused."""
    if not yes and not click.confirm(f"delete tenant {tenant_id} and every row it holds? this cannot be undone"):
        raise click.Abort()
    resp = cli.send("delete", f"/api/admin/tenants/{tenant_id}")
    if resp.status_code == HTTPStatus.GONE:
        cli.show_lines(
            {"tenant_id": tenant_id, "state": "deleted", "rows_removed": None},
            f"tenant {tenant_id} was already deleted",
        )
        return
    cli.check(
        resp,
        "DELETE /admin/tenants/{id}",
    )
    raw, deletion = cli.decode(resp, _DELETION, "DELETE /admin/tenants/{id}")
    if resp.status_code == HTTPStatus.ACCEPTED:
        cli.show_lines(
            raw,
            f"tenant {tenant_id} is closed and its deletion is underway; the hub finishes it in the background — "
            "'blizzard hub tenant list' shows it until it is gone",
        )
        return
    cli.show_lines(raw, f"deleted tenant {tenant_id} — {deletion.rows_removed} rows removed")
