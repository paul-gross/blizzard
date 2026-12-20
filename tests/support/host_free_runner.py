"""The export app's host-free graph and a runner child beneath it."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from winter_fleet.cli.config_inputs import packaged_flag_registry
from winter_fleet.foundation.registry.interface import Lifetime, port
from winter_fleet.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from winter_fleet.runner.app import create_app_for_export
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import BuiltRunner


@contextmanager
def export_host_free() -> Generator[tuple[OwnedChild, OwnedChild]]:
    """The export app's host-free graph and a runner child beneath it, lent a runner of its own, the child
    closed first."""
    host_free: OwnedChild = create_app_for_export(packaged_flag_registry()).state.host_free
    try:
        config = host_free.resolver.get(RunnerConfig)
        child = open_child(
            host_free,
            lifetime=Lifetime.RUNNER,
            owner="rn_export",
            values=ScopeValues((supply(port(BuiltRunner), BuiltRunner("rn_export", config)),)),
        )
        try:
            yield host_free, child
        finally:
            child.close()
    finally:
        host_free.close()
