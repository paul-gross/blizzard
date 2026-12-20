"""A hub verb or option behind a hub or fleet flag, asked of the hub it addresses (``bzh:flag-hides-behavior``)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from http import HTTPStatus
from typing import Any

import click
from pydantic import TypeAdapter

from winter_fleet.cli.flag_guard import flag_command, flag_option
from winter_fleet.foundation.flags import FlagRegistry
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.wire.flags import FlagsResponse

_FLAGS = TypeAdapter(FlagsResponse)


def hub_flags(ctx: click.Context) -> Mapping[str, bool]:
    """The addressed hub's flags answer; empty from a hub too old to answer."""
    cli: CliContext = ctx.params["cli"]
    resp = cli.send("get", "/api/flags")
    if resp.status_code == HTTPStatus.NOT_FOUND:
        return {}
    cli.check(resp, "GET /flags")
    _, answer = cli.decode(resp, _FLAGS, "GET /flags")
    return answer.flags


def hub_flag_command(flag: str, *, registry: FlagRegistry) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Hold a hub verb behind ``flag``."""
    return flag_command(flag, "hub", hub_flags, registry=registry)


def hub_flag_option(
    flag: str, *decls: str, registry: FlagRegistry, **attrs: Any
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Hold a hub verb's option behind ``flag``."""
    return flag_option(flag, "hub", hub_flags, *decls, registry=registry, **attrs)
