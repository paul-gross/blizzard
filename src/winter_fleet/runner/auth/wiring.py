"""The auth area's aliases onto the host and runner store adapters it is handed."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Ref, Registry, port
from winter_fleet.runner.auth.jti_cache import IJtiCache
from winter_fleet.runner.auth.tokens import IReadTokenRepository, IWriteTokenRepository


def register_host_store_ports(
    registry: Registry,
    jti_cache: Ref[IJtiCache],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IJtiCache), jti_cache)


def register_runner_store_ports(
    registry: Registry,
    tokens: Ref[IWriteTokenRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadTokenRepository), tokens)
    registry.alias(port(IWriteTokenRepository), tokens)
