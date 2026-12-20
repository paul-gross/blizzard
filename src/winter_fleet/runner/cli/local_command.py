"""Selected local command's validated collaborator scope: a runner verb that reads no running host and holds no worker
session.

Each verb names the owning areas its collaborators live in, so a selected verb loads none of its siblings'
registrations. Where a supplied runner carrier swaps an area's production provider, the area passes that carrier's
value through the override context its wiring declares. Each area's wiring is imported only when a verb names it."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import click

from winter_fleet.cli import command_root
from winter_fleet.cli import wiring as shared
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.registry.scopes import ScopeValue, ScopeValues, supply
from winter_fleet.foundation.roles import collaborator
from winter_fleet.runner.cli.command_base import SelectedCommand

if TYPE_CHECKING:
    from winter_fleet.runner.cli.children import RunnerCliCollaborators


def _borrows_nothing(ctx: click.Context) -> tuple[ScopeValue[Any], ...]:
    del ctx
    return ()


@collaborator
@dataclass(frozen=True)
class LocalArea:
    """One owning area a local verb composes, and the values it borrows from the invocation."""

    register: command_root.Area
    supplies: Callable[[click.Context], tuple[ScopeValue[Any], ...]] = _borrows_nothing

    def values(self, ctx: click.Context) -> tuple[ScopeValue[Any], ...]:
        """What the area borrows from this invocation."""
        return self.supplies(ctx)


class LocalCommand(SelectedCommand):
    """A verb over its own areas alone, borrowing the shared carrier's clocks and client factory."""

    def __init__(self, *args: Any, areas: Sequence[LocalArea], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.local_areas = tuple(areas)

    def areas(self) -> list[command_root.Area]:
        return [*super().areas(), *(area.register for area in self.local_areas)]

    def values(self, ctx: click.Context) -> ScopeValues:
        carrier = CliCollaborators.of(ctx)
        return ScopeValues(
            (
                supply(shared.CLIENT_FACTORY, carrier.client_factory),
                supply(shared.WALL_CLOCK, carrier.wall_clock),
                supply(shared.MONOTONIC_CLOCK, carrier.monotonic_clock),
                *(value for area in self.local_areas for value in area.values(ctx)),
            )
        )


class ExecCommand(LocalCommand):
    """A local verb that hands the process to another program: its callback returns that program's argv, and the
    command execs it only once its container has closed."""

    def invoke(self, ctx: click.Context) -> Any:
        argv: list[str] = super().invoke(ctx)
        try:
            os.execvp(argv[0], argv)
        except OSError as exc:
            raise click.ClickException(f"cannot run `{argv[0]}`: {exc}") from exc


def _provided(ctx: click.Context) -> RunnerCliCollaborators | None:
    from winter_fleet.runner.cli.children import RunnerCliCollaborators

    return RunnerCliCollaborators.provided(ctx)


def packaged_prompts() -> LocalArea:
    """The packaged workspace-prompt samples."""
    from winter_fleet.runner.harness import workspace_prompts_wiring

    return LocalArea(workspace_prompts_wiring.register)


def launcher() -> LocalArea:
    """The child-process launcher: a supplied carrier's, else the production one over the borrowed monotonic clock."""
    from winter_fleet.runner.process import wiring

    def values(ctx: click.Context) -> tuple[ScopeValue[Any], ...]:
        carrier = _provided(ctx)
        return (supply(wiring.LAUNCHER_OVERRIDE, wiring.LauncherOverride(carrier.children if carrier else None)),)

    return LocalArea(wiring.register, values)


def service() -> LocalArea:
    """The OpenCode 2 service transport: a supplied carrier's, else the production one."""
    from winter_fleet.runner.harness.opencode_v2 import wiring

    def values(ctx: click.Context) -> tuple[ScopeValue[Any], ...]:
        carrier = _provided(ctx)
        return (supply(wiring.SERVICE_OVERRIDE, wiring.ServiceOverride(carrier.service if carrier else None)),)

    return LocalArea(wiring.register, values)


def loopback() -> LocalArea:
    """The OpenCode compatibility loopback transport: a supplied carrier's, else the production one."""
    from winter_fleet.runner.harness.opencode.compatibility import wiring

    def values(ctx: click.Context) -> tuple[ScopeValue[Any], ...]:
        carrier = _provided(ctx)
        return (supply(wiring.LOOPBACK_OVERRIDE, wiring.LoopbackOverride(carrier.loopback if carrier else None)),)

    return LocalArea(wiring.register, values)


def usage_sampling() -> LocalArea:
    """The subscription sampler selector, over a client the carrier's factory builds and the container closes."""
    from winter_fleet.runner.subscriptions import wiring

    def values(ctx: click.Context) -> tuple[ScopeValue[Any], ...]:
        factory = CliCollaborators.of(ctx).client_factory
        return (supply(wiring.USAGE_CLIENT_SOURCE, wiring.UsageClientSource(factory)),)

    return LocalArea(wiring.register_command, values)
