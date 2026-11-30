"""The export app's host-free graph and a store-less runner child beneath it."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from blizzard.cli.config_inputs import packaged_flag_registry
from blizzard.foundation.registry.interface import Lifetime, port
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from blizzard.runner.api.app_roles import BorrowedRunner
from blizzard.runner.app import create_app_for_export


@contextmanager
def store_less_host_free() -> Generator[tuple[OwnedChild, OwnedChild]]:
    """The export app's host-free graph and a runner child beneath it lent no stores or binding, the child closed
    first."""
    host_free: OwnedChild = create_app_for_export(packaged_flag_registry()).state.host_free
    try:
        child = open_child(
            host_free,
            lifetime=Lifetime.RUNNER,
            owner="rn_store_less",
            values=ScopeValues((supply(port(BorrowedRunner), BorrowedRunner(None, None, None, None, None)),)),
        )
        try:
            yield host_free, child
        finally:
            child.close()
    finally:
        host_free.close()
