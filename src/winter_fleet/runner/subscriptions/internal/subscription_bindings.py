"""The production subscription bindings: the provider selectors over one HTTP client and one subprocess seam."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.process.child_env import IToolProfile, ToolProfileHolder
from winter_fleet.runner.subscriptions.bindings import ISubscriptionBindings
from winter_fleet.runner.subscriptions.credential_renewer import ICredentialRenewer
from winter_fleet.runner.subscriptions.internal.credential_renewer_factory import select_renewer
from winter_fleet.runner.subscriptions.internal.subscription_sampler_factory import select_sampler
from winter_fleet.runner.subscriptions.internal.usage_http_client import LazyUsageHttpClient
from winter_fleet.runner.subscriptions.one_shot_process import IOneShotProcess
from winter_fleet.runner.subscriptions.subscription_sampler import ISubscriptionSampler, SubscriptionSource


class SubscriptionBindings:
    """Samplers share ``http_client``; renewers launch over ``subprocess`` under the tool profile ``env``."""

    def __init__(
        self, subprocess: IOneShotProcess, http_client: LazyUsageHttpClient, clock: IClock, env: IToolProfile
    ) -> None:
        self._subprocess = subprocess
        self._http_client = http_client
        self._clock = clock
        self._env = env

    def sampler(self, source: SubscriptionSource) -> ISubscriptionSampler | None:
        return select_sampler(source, clock=self._clock, http_client=self._http_client)

    def renewer(self, source: SubscriptionSource) -> ICredentialRenewer | None:
        return select_renewer(source, clock=self._clock, subprocess=self._subprocess, env=self._env)


_conforms: type[ISubscriptionBindings] = SubscriptionBindings


def subscription_bindings(
    subprocess: IOneShotProcess, http_client: LazyUsageHttpClient, clock: IClock, env: ToolProfileHolder
) -> SubscriptionBindings:
    return SubscriptionBindings(subprocess, http_client, clock, env)
