"""``winter-fleet runner opencode attend``: take over a fleet OpenCode 2 session in the operator's own OpenCode."""

from __future__ import annotations

import os
from functools import partial

import click

from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.runner.cli.local_command import ExecCommand, service
from winter_fleet.runner.harness.opencode_v2.attend import (
    DEFAULT_OPENCODE_BINARY,
    AttendError,
    SessionHandover,
    attended_argv,
    parse_model_option,
)
from winter_fleet.runner.harness.opencode_v2.client import ModelReference
from winter_fleet.runner.harness.opencode_v2.driver import BIND_FAULTS, DriverCore
from winter_fleet.runner.harness.opencode_v2.registration import read_registration, registration_path
from winter_fleet.runner.harness.opencode_v2.transport import IServiceTransport


def _model_reference(ctx: click.Context, param: click.Parameter, value: str | None) -> ModelReference | None:
    del ctx, param
    if value is None:
        return None
    try:
        return parse_model_option(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc


@click.command(
    "attend",
    cls=ExecCommand,
    areas=[service()],
    collaborators={"service_transport": IServiceTransport, "monotonic_clock": IMonotonicClock},
)
@click.argument("session_id")
@click.option(
    "--model",
    "model",
    callback=_model_reference,
    help="The lease's model as provider/model[#variant]; the session is switched to it when it runs another.",
)
@click.option(
    "--opencode",
    "binary",
    default=DEFAULT_OPENCODE_BINARY,
    show_default=True,
    help="The OpenCode 2 executable that opens the session.",
)
def opencode_attend(
    session_id: str,
    model: ModelReference | None,
    binary: str,
    service_transport: IServiceTransport,
    monotonic_clock: IMonotonicClock,
) -> list[str]:
    """Take over a fleet OpenCode 2 session in the operator's own OpenCode.

    Interrupts the session's tree, best effort, replaces its rules with the attended set, switches it to --model when
    it runs another, then runs the --opencode executable on it. Refuses a session no Winter Fleet runner minted. The
    runner's takeover composes this; a later driven resume re-applies the unattended rules and the lease's agent."""
    path = registration_path(os.environ)
    try:
        core = DriverCore(
            lambda: read_registration(path) if path is not None else None,
            service_transport,
            monotonic_clock=monotonic_clock,
        )
    except BIND_FAULTS as exc:
        raise click.ClickException(f"no OpenCode service holds the session: {exc}") from exc
    try:
        SessionHandover(core, os.environ, warn=partial(click.echo, err=True), monotonic_clock=monotonic_clock).prepare(
            session_id, model
        )
    except AttendError as exc:
        raise click.ClickException(str(exc)) from exc
    return attended_argv(binary, session_id)
