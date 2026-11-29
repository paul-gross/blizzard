"""The offline half of ``dev check-invariants`` for a stopped hub store: a CLI root over the hub local root, resolving
the hub's invariant checker port from the verb's own area alone."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import cast

import click

from blizzard.foundation.clock import IClock
from blizzard.foundation.invariants import Violation
from blizzard.foundation.registry.interface import Registry, port
from blizzard.foundation.registry.scopes import supply
from blizzard.hub.cli.local_collaborators import HubLocalCollaborators
from blizzard.hub.cli.local_command import load_config
from blizzard.hub.cli.local_root import SelectedArea, local_root
from blizzard.hub.cli.local_wiring import register_check_invariants
from blizzard.hub.config import ConfigError, HubConfig
from blizzard.hub.domain.observability.invariants import IHubInvariantChecker
from blizzard.hub.store.wiring import register_invariant_checker


def load(inputs: HubLocalCollaborators, directory: str, *, allow_external_db: bool = False) -> HubConfig:
    """The hub runtime root's config; a refused one is a ``ClickException``, raised before any store opens."""
    try:
        return load_config(inputs, directory, allow_external_db=allow_external_db)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc


def invariant_area(registry: Registry) -> None:
    """The verb's one area: the bounded checker registration, aliased onto its port."""
    register_check_invariants(registry, register_invariant_checker(registry))


@contextmanager
def open_check(config: HubConfig, inputs: HubLocalCollaborators) -> Generator[Callable[[], list[Violation]]]:
    """Open ``config``'s store; yield the check over it. The store is closed as the block ends."""
    with local_root(
        config,
        inputs,
        graph=SelectedArea(),
        areas=(invariant_area,),
        values=(supply(port(IClock), inputs.clock),),
        owner="dev check-invariants",
        collaborators={"checker": IHubInvariantChecker},
    ) as resolved:
        yield cast("IHubInvariantChecker", resolved["checker"]).run
