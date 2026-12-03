"""The auth area's aliases onto the host store adapters it is handed, and the JTI cache an app built without a host
root borrows."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.auth.jti_cache import IJtiCache
from blizzard.runner.auth.tokens import IReadTokenRepository, IWriteTokenRepository


def register_host_store_ports(
    registry: Registry,
    jti_cache: Ref[IJtiCache],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IJtiCache), jti_cache)
    registry.optional(port(IJtiCache), jti_cache, lifetime=Lifetime.PROCESS)


def register_runner_store_ports(
    registry: Registry,
    tokens: Ref[IWriteTokenRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadTokenRepository), tokens)
    registry.alias(port(IWriteTokenRepository), tokens)


#: What answers a resolution of this area's store-backed reads on a graph with no store.
RUNNER_STORE = "runner store"


def register_store_free(registry: Registry) -> None:
    """Declare this area's store ports on a graph with no store: the runner's tokens absent, the JTI cache ``None``."""
    registry.absent(port(IReadTokenRepository), lifetime=Lifetime.RUNNER, label=RUNNER_STORE)
    registry.optional(port(IJtiCache), None, lifetime=Lifetime.PROCESS)
