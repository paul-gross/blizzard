"""``blizzard hub secret`` — operator verbs over the write-only secret store.

``create`` and ``set`` read the value from stdin only, so it never appears in argv, shell history, or
the process list; no verb prints a value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.cli.refusal import refusal_of
from winter_fleet.foundation.setting_names import HUB_DIR
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.local_collaborators import HubLocalCollaborators
from winter_fleet.hub.cli.local_command import LocalCommand, LocalInputs, load_config
from winter_fleet.hub.cli.views import Listing
from winter_fleet.wire.secret import SECRET_ALREADY_EXISTS, SECRET_NOT_FOUND, SecretView

if TYPE_CHECKING:
    from winter_fleet.cli.command_root import Area
    from winter_fleet.hub.cli.local_root import GraphShape
    from winter_fleet.hub.cli.local_services import KeyRotation

_SECRET = TypeAdapter(SecretView)
_SECRETS = TypeAdapter(list[SecretView])


class SecretListing(Listing):
    empty = "no secrets yet"

    def line(self, row: Any) -> str:
        secret = cast(SecretView, row)
        marker = "retired" if secret.retired else "enabled"
        return f"{secret.name}  r{secret.revision}  {marker}"


@click.group("secret", cls=GetGroup)
def secret_group() -> None:
    """Manage the write-only secret store."""


def _stdin_value() -> str:
    value = click.get_text_stream("stdin").read().rstrip("\r\n")
    if not value:
        raise click.ClickException("refusing an empty secret value — pipe the value on stdin")
    return value


@secret_group.command("create", cls=FleetCommand)
@click.argument("name")
def secret_create(cli: CliContext, name: str) -> None:
    """Store a new secret NAME, its value read from stdin — never an argument.

    Refused for a name that already exists — replace it with `secret set`. Trailing CR/LF is
    stripped; an empty value is refused."""
    value = _stdin_value()
    resp = cli.send("post", "/api/secrets", json_body={"name": name, "value": value}, door=True)
    refusal = refusal_of(resp)
    if refusal.type == SECRET_ALREADY_EXISTS:
        raise click.ClickException(
            f"{refusal.message or f'secret {name} already exists'} — replace it with `secret set`"
        )
    cli.check(resp, "POST /secrets")
    raw, secret = cli.decode(resp, _SECRET, "POST /secrets")
    cli.show_lines(raw, f"secret {name} created at revision {secret.revision}")


@secret_group.command("set", cls=FleetCommand)
@click.argument("name")
def secret_set(cli: CliContext, name: str) -> None:
    """Replace NAME's value, read from stdin — never an argument.

    Refused for a name that does not exist — create it with `secret create`. Trailing CR/LF is
    stripped; an empty value is refused."""
    value = _stdin_value()
    resp = cli.send("put", f"/api/secrets/{name}/value", json_body={"value": value}, door=True)
    if refusal_of(resp).type == SECRET_NOT_FOUND:
        raise click.ClickException(f"unknown secret {name} — create it with `secret create`")
    cli.check(resp, "PUT /secrets/{name}/value")
    raw, secret = cli.decode(resp, _SECRET, "PUT /secrets/{name}/value")
    cli.show_lines(raw, f"secret {name} set at revision {secret.revision}")


def _rotate_key_preconditions(inputs: HubLocalCollaborators, params: dict[str, Any]) -> LocalInputs:
    return LocalInputs(load_config(inputs, params.pop("directory")))


def _rotate_key_graph() -> GraphShape:
    from winter_fleet.hub.cli.local_root import StoreBacked, rotation_tenants

    return StoreBacked(rotation_tenants)


def _rotate_key_areas() -> list[Area]:
    from winter_fleet.hub.cli.local_wiring import register_rotate_key

    return [register_rotate_key]


def _rotate_key_collaborators() -> dict[str, type[object]]:
    from winter_fleet.hub.cli.local_services import KeyRotation

    return {"rotation": KeyRotation}


def _rotate_key_refusals() -> tuple[type[Exception], ...]:
    from winter_fleet.foundation.secrets.sealing import SecretRotationConflict
    from winter_fleet.hub.config import ConfigError

    return (ConfigError, SecretRotationConflict)


@secret_group.command(
    "rotate-key",
    cls=LocalCommand,
    graph=_rotate_key_graph,
    areas=_rotate_key_areas,
    collaborators=_rotate_key_collaborators,
    prepare=_rotate_key_preconditions,
    refusals=_rotate_key_refusals,
)
@click.option(
    "--dir",
    "directory",
    default=".",
    envvar=HUB_DIR.envvars,
    help="Hub runtime directory (overrides $WH_DIR).",
)
def secret_rotate_key(rotation: KeyRotation) -> None:
    """Re-seal every open tenant's secrets under the hub's current key — offline, on the hub host.

    Directory mode mints a new generation and promotes it once every tenant is re-sealed; env mode
    re-seals under $WH_SECRET_KEY, opening older rows through $WH_SECRET_KEY_PREVIOUS. A race
    with a replace leaves the old key current and exits non-zero — re-run it."""
    result = rotation.run()
    click.echo(f"re-sealed {result.resealed} secret(s) under key generation {result.key_id}")


@secret_group.command("list", cls=FleetCommand)
@click.option("--include-retired", "include_retired", is_flag=True, default=False, help="Also list retired secrets.")
def secret_list(cli: CliContext, include_retired: bool) -> None:
    """List secrets — name, revision, retired. Never a value."""
    params = {"include_retired": "true"} if include_retired else None
    raw, secrets = cli.decode(cli.get("/api/secrets", "GET /secrets", params=params), _SECRETS, "GET /secrets")
    cli.show(raw, SecretListing(secrets))


@secret_group.command("get", cls=FleetCommand)
@click.argument("name")
def secret_show(cli: CliContext, name: str) -> None:
    """Show NAME's metadata — revision, who replaced it and when. Never its value."""
    raw, secret = cli.decode(cli.get(f"/api/secrets/{name}", "GET /secrets/{name}"), _SECRET, "GET /secrets/{name}")
    state = "retired" if secret.retired else "enabled"
    used_by = ", ".join(f"{r.kind} {r.label or r.key}" for r in secret.references) or "-"
    cli.show_lines(
        raw,
        f"{secret.name}  revision {secret.revision}  {state}",
        f"created {secret.created_at}",
        f"replaced {secret.replaced_at} by {secret.replaced_by}",
        f"used by {used_by}",
    )


@secret_group.command("retire", cls=FleetCommand)
@click.argument("name")
def secret_retire(cli: CliContext, name: str) -> None:
    """Retire NAME — a reversible brake; a retired secret cannot be replaced.

    Refused while an active record still uses it; the refusal names those records."""
    _set_lifecycle(cli, name, verb="retire")


@secret_group.command("enable", cls=FleetCommand)
@click.argument("name")
def secret_enable(cli: CliContext, name: str) -> None:
    """Re-enable a retired NAME."""
    _set_lifecycle(cli, name, verb="enable")


def _set_lifecycle(cli: CliContext, name: str, *, verb: str) -> None:
    operation = f"POST /secrets/{{name}}/{verb}"
    resp = cli.post(f"/api/secrets/{name}/{verb}", operation, door=True)
    raw, secret = cli.decode(resp, _SECRET, operation)
    state = "retired" if secret.retired else "enabled"
    cli.show_lines(raw, f"secret {name} is now {state}")
