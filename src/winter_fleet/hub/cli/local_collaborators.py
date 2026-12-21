"""The hub local verbs' carrier: the process inputs a verb against local state reads (``bzh:dependency-injection``).

An invoker hands its own to the root group as ``obj``; with none, the production inputs are read here, once."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property

import click

from winter_fleet.cli.config_inputs import packaged_flag_registry, strict_config
from winter_fleet.foundation.clock import IClock, SystemClock, resolve_clock
from winter_fleet.foundation.flags import FlagRegistry
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.setting_names import HUB_STRICT_CONFIG


@collaborator
@dataclass(frozen=True)
class HubLocalCollaborators:
    """The environment, flag registry, strict mode and clock a local verb acts on. The clock is chosen when first
    read, so a serving verb refused before then chooses none."""

    environ: Mapping[str, str]
    flag_registry: FlagRegistry
    strict: bool
    clock_of: Callable[[], IClock]

    @cached_property
    def clock(self) -> IClock:
        return self.clock_of()

    @classmethod
    def offline(cls, ctx: click.Context) -> HubLocalCollaborators:
        """The invoker's carrier, else the inputs of a one-shot verb, on the system clock."""
        return ctx.find_object(cls) or cls._production(lambda _environ: SystemClock())

    @classmethod
    def serving(cls, ctx: click.Context) -> HubLocalCollaborators:
        """The invoker's carrier, else the inputs of a serving process, on the clock its environment asks for."""
        return ctx.find_object(cls) or cls._production(resolve_clock)

    @classmethod
    def _production(cls, clock_of: Callable[[Mapping[str, str]], IClock]) -> HubLocalCollaborators:
        environ = dict(os.environ)
        return cls(
            environ=environ,
            flag_registry=packaged_flag_registry(),
            strict=strict_config(HUB_STRICT_CONFIG),
            clock_of=lambda: clock_of(environ),
        )
