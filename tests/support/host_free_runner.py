"""The export app's host-free graph and a store-less runner child beneath it."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from blizzard.cli.config_inputs import packaged_flag_registry
from blizzard.foundation.registry.interface import Lifetime, port
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from blizzard.runner.app import create_app_for_export
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_config import BuiltRunner


@contextmanager
def store_less_host_free() -> Generator[tuple[OwnedChild, OwnedChild]]:
    """The export app's host-free graph and a runner child beneath it, lent a runner of its own and handed no
    stores, the child closed first."""
    host_free: OwnedChild = create_app_for_export(packaged_flag_registry()).state.host_free
    try:
        config = host_free.resolver.get(RunnerConfig)
        child = open_child(
            host_free,
            lifetime=Lifetime.RUNNER,
            owner="rn_store_less",
            values=ScopeValues((supply(port(BuiltRunner), BuiltRunner("rn_store_less", config)),)),
        )
        try:
            yield host_free, child
        finally:
            child.close()
    finally:
        host_free.close()
