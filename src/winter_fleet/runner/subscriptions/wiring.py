"""Subscription sampling: the host's infrastructure, and a probing command's selector."""

from collections.abc import Iterator
from dataclasses import dataclass

from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.runner.subscriptions.bindings import ISubscriptionBindings
from winter_fleet.runner.subscriptions.internal.subprocess_one_shot_process import SubprocessOneShotProcess
from winter_fleet.runner.subscriptions.internal.subscription_bindings import subscription_bindings
from winter_fleet.runner.subscriptions.internal.subscription_sampler_factory import SamplerSelector
from winter_fleet.runner.subscriptions.internal.usage_http_client import (
    IUsageClientFactory,
    LazyUsageHttpClient,
    OwnedUsageClient,
)
from winter_fleet.runner.subscriptions.one_shot_process import IOneShotProcess
from winter_fleet.runner.subscriptions.subscription_sampler import ISamplerSelector


@dataclass(frozen=True)
class UsageClientSource:
    """Builds the HTTP client a probing command owns and closes with its container."""

    open: IUsageClientFactory


def open_usage_http_client() -> Iterator[LazyUsageHttpClient]:
    """Own the lazy sampler client even when no sampler ever opens its transport."""
    client = LazyUsageHttpClient()
    try:
        yield client
    finally:
        client.close()


def register_host_infrastructure(registry: Registry) -> None:
    registry.resource(open_usage_http_client, lifetime=Lifetime.PROCESS)
    one_shot = registry.service(SubprocessOneShotProcess, lifetime=Lifetime.PROCESS)
    registry.alias(port(IOneShotProcess), one_shot)
    bindings = registry.factory(subscription_bindings, lifetime=Lifetime.PROCESS)
    registry.alias(port(ISubscriptionBindings), bindings)


USAGE_CLIENT_SOURCE = port(UsageClientSource)


def open_command_usage_client(source: UsageClientSource) -> Iterator[OwnedUsageClient]:
    with source.open() as client:
        yield OwnedUsageClient(client)


def register_command(registry: Registry) -> None:
    """A probing command's sampler selector, over the borrowed wall clock and a client the command owns."""
    registry.context(USAGE_CLIENT_SOURCE, lifetime=Lifetime.COMMAND)
    registry.resource(open_command_usage_client, lifetime=Lifetime.COMMAND)
    selector = registry.service(SamplerSelector, lifetime=Lifetime.COMMAND)
    registry.alias(port(ISamplerSelector), selector)
