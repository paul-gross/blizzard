"""``blizzard hub login``/``logout``/``rotate-signing-key`` — bare verbs over the hub's own ``/api/auth`` surface."""

from __future__ import annotations

import click

from winter_fleet.foundation.operator_sessions import SessionStoreClosed
from winter_fleet.hub.cli import login as cli_login
from winter_fleet.hub.cli.command import AuthCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.session_service import SessionService

#: ``login`` and ``logout`` also write through the session service, which stays off the recorded surface.
_SESSION_VERB: dict[str, type[object]] = {"cli": CliContext, "session_service": SessionService}


def _refuse_where_closed(session_service: SessionService) -> None:
    """Refuse before any call to the hub, so a sign-in that cannot be kept is never minted."""
    try:
        session_service.ensure_open()
    except SessionStoreClosed as exc:
        raise click.ClickException(str(exc)) from exc


@click.command("rotate-signing-key", cls=AuthCommand)
def rotate_signing_key(cli: CliContext) -> None:
    """Rotate the hub's signing key: a new key signs from now on, tokens already issued
    still verify, and the hub needs no restart. Refused under ``auth.mode = "none"``, which
    has no key. Needs the ``user:manage`` permission, and under ``auth.mode = "oauth"`` a
    hub session (``blizzard hub login``)."""
    cli.post(
        "/api/auth/rotate-signing-key",
        "POST /auth/rotate-signing-key",
    )
    click.echo("signing key rotated")


@click.command(cls=AuthCommand, collaborators=_SESSION_VERB)
@click.option(
    "--paste",
    "paste",
    is_flag=True,
    default=False,
    help="Use the paste-code flow (no local loopback listener) instead of opening a browser.",
)
@click.option(
    "--no-browser", "no_browser", is_flag=True, default=False, help="Print the login URL instead of opening it."
)
def login(cli: CliContext, session_service: SessionService, paste: bool, no_browser: bool) -> None:
    """Log into the hub — opens the browser to authorize and stores the
    resulting session token locally. ``--paste`` uses the paste-code fallback for a
    shell with no reachable loopback listener; ``--no-browser`` still runs the loopback
    flow, printing the URL."""
    _refuse_where_closed(session_service)
    try:
        flow = (
            cli_login.Login.paste_code(
                cli.hub_url, client_factory=cli.client_factory, prompt_for_code=lambda: click.prompt("Paste the code")
            )
            if paste
            else cli_login.Login.loopback(cli.hub_url, client_factory=cli.client_factory, open_browser=not no_browser)
        )
        token = flow.token()
    except cli_login.LoginError as exc:
        raise click.ClickException(f"login failed: {exc}") from exc
    session_service.login(cli.hub_url, token)
    click.echo(f"logged in to {cli.hub_url}")


@click.command(cls=AuthCommand, collaborators=_SESSION_VERB)
def logout(cli: CliContext, session_service: SessionService) -> None:
    """Log out of the hub — deletes the locally stored session token and
    revokes it at the hub, so it stops resolving even if it leaked. A no-op (locally)
    if never logged in; the revoke call is best-effort (a hub already unreachable, or
    an already-expired session, does not block the local cleanup)."""
    _refuse_where_closed(session_service)
    session_service.logout(cli.hub_url, revoke=lambda: cli.send("post", "/api/auth/logout"))
    click.echo(f"logged out of {cli.hub_url}")
