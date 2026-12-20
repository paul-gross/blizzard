"""Selects the sampler binding for one declared provider subscription.

A ``provider -> binding`` map, confined to ``internal/`` (``bzh:dependency-inversion``) so
the seam root stays free of both ``httpx2`` and any one provider's binding. A provider with
no known binding selects ``None`` — declared, but unsampled, never a config-load failure."""

from __future__ import annotations

from collections.abc import Callable

import httpx2

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.subscriptions.internal.anthropic_subscription_sampler import (
    DEFAULT_USAGE_API_BASE as ANTHROPIC_USAGE_API_BASE,
)
from winter_fleet.runner.subscriptions.internal.anthropic_subscription_sampler import AnthropicSubscriptionSampler
from winter_fleet.runner.subscriptions.internal.openai_subscription_sampler import (
    DEFAULT_USAGE_API_BASE as OPENAI_USAGE_API_BASE,
)
from winter_fleet.runner.subscriptions.internal.openai_subscription_sampler import OpenAISubscriptionSampler
from winter_fleet.runner.subscriptions.internal.usage_http_client import OwnedUsageClient
from winter_fleet.runner.subscriptions.subscription_sampler import (
    PROVIDER_ANTHROPIC,
    PROVIDER_OPENAI,
    ISubscriptionSampler,
    SubscriptionSource,
)


def select_sampler(
    declaration: SubscriptionSource,
    *,
    clock: IClock,
    http_client: Callable[[], httpx2.Client],
) -> ISubscriptionSampler | None:
    """The sampler ``declaration.provider`` binds to, or ``None`` for an unknown provider."""
    if declaration.provider == PROVIDER_ANTHROPIC:
        return AnthropicSubscriptionSampler(
            credentials_path=declaration.credentials_path,
            http_client=http_client,
            clock=clock,
            usage_api_base=declaration.usage_api_base or ANTHROPIC_USAGE_API_BASE,
        )
    if declaration.provider == PROVIDER_OPENAI:
        return OpenAISubscriptionSampler(
            credentials_path=declaration.credentials_path,
            http_client=http_client,
            clock=clock,
            usage_api_base=declaration.usage_api_base or OPENAI_USAGE_API_BASE,
        )
    return None


class SamplerSelector:
    """Selects each declaration's sampler over one wall clock and one HTTP client the command owns."""

    def __init__(self, clock: IClock, http_client: OwnedUsageClient) -> None:
        self._clock = clock
        self._http_client = http_client

    def select(self, declaration: SubscriptionSource) -> ISubscriptionSampler | None:
        return select_sampler(declaration, clock=self._clock, http_client=self._http_client)
