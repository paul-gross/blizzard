"""The provider-selected bindings of a declared subscription, as a caller outside this area takes them."""

from __future__ import annotations

from typing import Protocol

from winter_fleet.runner.subscriptions.credential_renewer import ICredentialRenewer
from winter_fleet.runner.subscriptions.subscription_sampler import ISubscriptionSampler, SubscriptionSource

__all__ = ["ISubscriptionBindings"]


class ISubscriptionBindings(Protocol):
    """Selects one declared subscription's bindings by its provider; ``None`` for a provider that binds none."""

    def sampler(self, source: SubscriptionSource) -> ISubscriptionSampler | None: ...

    def renewer(self, source: SubscriptionSource) -> ICredentialRenewer | None: ...
