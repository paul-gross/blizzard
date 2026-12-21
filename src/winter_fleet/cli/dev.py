"""``winter-fleet dev <cmd>`` — a hidden developer/operator surface.

Not part of the product CLI (``hub`` / ``runner``): these verbs inspect a store's raw
facts for debugging and crash-recovery verification, so the group is ``hidden=True``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from functools import partial
from http import HTTPStatus
from typing import Any, cast

import click
from click.core import ParameterSource
from pydantic import TypeAdapter

from winter_fleet.cli import command_root
from winter_fleet.cli import wiring as shared
from winter_fleet.cli.answer import decode_answer, peer_address
from winter_fleet.cli.collaborators import CliCollaborators, HTTPError
from winter_fleet.cli.operator_trace import OperatorTrace
from winter_fleet.cli.refusal import refusal_of
from winter_fleet.foundation.invariants import Violation
from winter_fleet.foundation.operator_sessions.internal.session_file import SessionFile
from winter_fleet.foundation.registry.scopes import ScopeValue, ScopeValues, supply
from winter_fleet.foundation.setting_names import HUB_URL, RUNNER_DIR, RUNNER_URL
from winter_fleet.hub.cli.collaborators import HubCliCollaborators
from winter_fleet.hub.cli.context import ENV_HUB_URL, CliContext
from winter_fleet.hub.cli.session_service import SessionService
from winter_fleet.runner.cli.daemon import DaemonDoor, DaemonTarget
from winter_fleet.runner.cli.env import ENV_LOCAL_API_URL, ENV_RUNNER_DIR
from winter_fleet.wire.invariants import INVARIANTS_IN_PROGRESS, InvariantsResponse

# The hub's fact checks read every chunk, so a client waits longer than the verbs' fifteen seconds.
CHECK_TIMEOUT = 60.0
_HUB_PATH = "/api/admin/invariants"
_HOST_PATH = "/api/host/invariants"
_RUNNING = "another invariant check is running — try again when it finishes"


@click.group(hidden=True)
@click.pass_context
def dev(ctx: click.Context) -> None:
    """Developer tools for checking a hub's or runner's stores."""
    # The session service the `hub` group wires, read-only here: the client mode only loads a stored session.
    HubCliCollaborators.resolve(ctx, lambda: SessionService(SessionFile.of()))


@dev.command("check-invariants")
@click.option("--runner-dir", "runner_dir", default=None, help="Offline: host directory whose runner store to check.")
@click.option("--hub-dir", "hub_dir", default=None, help="Offline: hub runtime directory to check.")
@click.option(
    "--allow-external-db",
    "allow_external_db",
    is_flag=True,
    default=False,
    help="Offline: proceed even if --hub-dir's config names a database outside that directory.",
)
@click.option(
    "--hub-url",
    "hub_url",
    default=None,
    envvar=HUB_URL.envvars,
    help=f"Client: ask the running hub at this URL, as the `winter hub login` session (overrides ${ENV_HUB_URL}).",
)
@click.option(
    "--dir",
    "directory",
    default=None,
    envvar=ENV_RUNNER_DIR,
    help=f"Client: ask the running host whose socket this directory holds (overrides ${RUNNER_DIR.name}).",
)
@click.option(
    "--runner-url",
    "runner_url",
    default=None,
    envvar=ENV_LOCAL_API_URL,
    help=f"Client: ask the running host's local API over TCP (overrides ${RUNNER_URL.name}).",
)
@click.pass_context
def check_invariants_cmd(
    ctx: click.Context,
    runner_dir: str | None,
    hub_dir: str | None,
    allow_external_db: bool,
    hub_url: str | None,
    directory: str | None,
    runner_url: str | None,
) -> None:
    """Check a runner's store, a hub's store, or both for broken invariants.

    Offline, against stopped stores: ``--runner-dir`` and/or ``--hub-dir``. Client, against running daemons:
    ``--hub-url`` (or ``$WH_URL``) for the hub, ``--dir`` (or ``$WR_DIR``) or ``--runner-url`` (or
    ``$WR_URL``) for the host; the two kinds of option never mix. Exit 0 when every invariant holds;
    exit 1 listing each violation's slug and detail, or naming a daemon that could not be asked.
    """
    offline = runner_dir is not None or hub_dir is not None or allow_external_db
    client_on_commandline = [
        flag
        for param, flag in (("hub_url", "--hub-url"), ("directory", "--dir"), ("runner_url", "--runner-url"))
        if ctx.get_parameter_source(param) == ParameterSource.COMMANDLINE
    ]
    if offline:
        if client_on_commandline:
            raise click.UsageError(
                f"{', '.join(client_on_commandline)} ask running daemons and cannot be mixed with "
                "--runner-dir, --hub-dir or --allow-external-db, which read stopped stores"
            )
        if runner_dir is None and hub_dir is None:
            raise click.UsageError("--allow-external-db needs a store to check: pass --runner-dir and/or --hub-dir")
        _check_offline(ctx, runner_dir, hub_dir, allow_external_db)
        return
    if hub_url is None and directory is None and runner_url is None:
        raise click.UsageError(
            "pass --runner-dir and/or --hub-dir to check stopped stores, or --hub-url and/or --dir/--runner-url "
            "to ask running daemons"
        )
    _check_running(ctx, hub_url, directory, runner_url)


#: Opens one stopped store's root, yielding the check over it.
type _Opener = Callable[[], AbstractContextManager[Callable[[], list[Violation]]]]


def _check_offline(ctx: click.Context, runner_dir: str | None, hub_dir: str | None, allow_external_db: bool) -> None:
    """Load every named store's config before any store opens, then hold each root open while all are checked.

    Each half imports only once its directory is named, so one store's check loads nothing of the other's."""
    openers: list[_Opener] = []
    if runner_dir is not None:
        from winter_fleet.runner.cli import invariants as runner_half
        from winter_fleet.runner.cli.directory import load_host

        # An operator runs this long after any crash recovery has finished.
        openers.append(partial(runner_half.open_check, load_host(runner_dir).host_view(), after_recovery=True))
    if hub_dir is not None:
        from winter_fleet.hub.cli import invariants as hub_half
        from winter_fleet.hub.cli.local_collaborators import HubLocalCollaborators

        inputs = HubLocalCollaborators.offline(ctx)
        config = hub_half.load(inputs, hub_dir, allow_external_db=allow_external_db)
        openers.append(partial(hub_half.open_check, config, inputs))
    with ExitStack() as roots:
        checks = [roots.enter_context(opener()) for opener in openers]
        violations = [violation for check in checks for violation in check()]
    _report(violations)


def _report(violations: list[Violation], failures: list[str] | None = None) -> None:
    """Print the verdict: ``invariants hold`` only when nothing was found and nothing failed to run."""
    failures = failures or []
    if not violations and not failures:
        click.echo("invariants hold")
        return
    for violation in violations:
        click.echo(str(violation), err=True)
    problems = [*failures, *([f"{len(violations)} invariant violation(s)"] if violations else [])]
    raise click.ClickException("\n".join(problems))


def _check_running(ctx: click.Context, hub_url: str | None, directory: str | None, runner_url: str | None) -> None:
    """Ask each named daemon, so one that fails does not hide the other's verdict.

    One ``COMMAND`` container holds what the asks are made with, composed from the named daemons' areas alone."""
    carrier = CliCollaborators.of(ctx)
    areas: list[command_root.Area] = [shared.register]
    values: list[ScopeValue[Any]] = [
        supply(shared.CLIENT_FACTORY, carrier.client_factory),
        supply(shared.TRACE_HEADERS, OperatorTrace.source(ctx)),
        supply(shared.WALL_CLOCK, carrier.wall_clock),
        supply(shared.MONOTONIC_CLOCK, carrier.monotonic_clock),
    ]
    collaborators: dict[str, type[object]] = {}
    if hub_url is not None:
        from winter_fleet.hub.cli import wiring as hub_client

        areas.append(hub_client.register)
        options = hub_client.ConnectionOptions(hub_url=hub_url, as_json=False, tenant=None)
        values.append(supply(hub_client.SESSION_SERVICE, HubCliCollaborators.of(ctx).sessions))
        values.append(supply(hub_client.CONNECTION_OPTIONS, options))
        collaborators["hub"] = CliContext
    if directory is not None or runner_url is not None:
        from winter_fleet.runner.cli import daemon_wiring

        areas.append(daemon_wiring.register)
        values.append(supply(daemon_wiring.TARGET, DaemonTarget(directory, runner_url, None)))
        collaborators["host"] = DaemonDoor
    violations: list[Violation] = []
    failures: list[str] = []
    with command_root.command_scope(
        areas, owner=ctx.command_path, values=ScopeValues(tuple(values)), collaborators=collaborators
    ) as resolved:
        asks: list[Callable[[], list[Violation]]] = []
        if hub_url is not None:
            cli = cast("CliContext", resolved["hub"])
            asks.append(lambda: _ask_hub(cli, hub_url))
        if directory is not None or runner_url is not None:
            door = cast("DaemonDoor", resolved["host"])
            asks.append(lambda: _ask_host(door, directory, runner_url))
        for ask in asks:
            try:
                violations.extend(ask())
            except click.UsageError:
                raise
            except click.ClickException as exc:
                failures.append(exc.message)
    _report(violations, failures)


def _ask_hub(cli: CliContext, hub_url: str) -> list[Violation]:
    where = f"hub at {peer_address(hub_url)}"
    try:
        resp = cli.send("get", _HUB_PATH, timeout=CHECK_TIMEOUT)
        # Old-hub fallback for a body with no problem type; removed with the other old-hub fallbacks at 0.6.
        # ast-grep-ignore: bzh:cli-refusal-body-confined
        if resp.status_code == HTTPStatus.CONFLICT and refusal_of(resp).type in (None, INVARIANTS_IN_PROGRESS):
            raise click.ClickException(_RUNNING)
        cli.check(resp, "check-invariants")
    except click.ClickException as exc:
        raise click.ClickException(f"{where}: {exc.message}") from exc
    _, parsed = decode_answer(
        resp, TypeAdapter(InvariantsResponse), verb="check-invariants", peer="the hub", where=hub_url
    )
    return _violations(parsed)


def _ask_host(door: DaemonDoor, directory: str | None, runner_url: str | None) -> list[Violation]:
    """Reached as the runner verbs reach it: ``--runner-url`` over TCP when it outranks ``--dir``, else the socket."""
    try:
        daemon = door("check-invariants")
    except click.UsageError:
        raise
    except click.ClickException as exc:
        raise click.ClickException(
            f"runner host at {peer_address(runner_url) if runner_url else directory}: {exc.message}"
        ) from exc
    where = f"runner host at {peer_address(daemon.where)}"
    try:
        with daemon.client:
            # Sent raw, so the check already running is told by its refusal type, not taken as a failed request.
            resp = daemon.client.get(_HOST_PATH, timeout=CHECK_TIMEOUT)
        if (reading := daemon.refusal(resp)) is not None:
            if reading.type == INVARIANTS_IN_PROGRESS:
                raise click.ClickException(_RUNNING)
            raise daemon.refused(resp, reading)
    except HTTPError as exc:
        raise click.ClickException(f"{where}: could not be reached ({exc})") from exc
    except click.ClickException as exc:
        raise click.ClickException(f"{where}: {exc.message}") from exc
    _, parsed = decode_answer(
        resp,
        TypeAdapter(InvariantsResponse),
        verb="check-invariants",
        peer="the runner host",
        where=daemon.where,
        remedy="restart it on this build",
    )
    return _violations(parsed)


def _violations(parsed: InvariantsResponse) -> list[Violation]:
    return [Violation(invariant=v.invariant, detail=v.detail) for v in parsed.violations]
