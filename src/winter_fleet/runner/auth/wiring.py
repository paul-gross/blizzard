"""The auth area's aliases onto the host and runner store adapters it is handed, and its checks of signed-in people."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.runner.auth.jti_cache import IJtiCache
from winter_fleet.runner.auth.sign_in_checks import ISignInRecords, sign_in_background, sign_in_checks
from winter_fleet.runner.auth.tokens import IReadTokenRepository, IWriteTokenRepository


def register_host_store_ports(
    registry: Registry,
    jti_cache: Ref[IJtiCache],
    sign_in_checks: Ref[ISignInRecords],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IJtiCache), jti_cache)
    registry.alias(port(ISignInRecords), sign_in_checks)


def register_runner_store_ports(
    registry: Registry,
    tokens: Ref[IWriteTokenRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadTokenRepository), tokens)
    registry.alias(port(IWriteTokenRepository), tokens)


def register_sign_in_checks(registry: Registry) -> None:
    """The host's checks of its signed-in people with the hub, over its records, the hub's answers and the clock."""
    registry.factory(sign_in_background, lifetime=Lifetime.PROCESS)
    registry.factory(sign_in_checks, lifetime=Lifetime.PROCESS)
