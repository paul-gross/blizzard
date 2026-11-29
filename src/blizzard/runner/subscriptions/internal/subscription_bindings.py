"""The production subscription bindings: the provider selectors over one HTTP client and one subprocess seam."""

from __future__ import annotations

from blizzard.foundation.clock import IClock
from blizzard.runner.process.child_env import IToolProfile, ToolProfileHolder
from blizzard.runner.process.child_processes import IChildProcesses
from blizzard.runner.subscriptions.bindings import ISubscriptionBindings
from blizzard.runner.subscriptions.credential_renewer import ICredentialRenewer
from blizzard.runner.subscriptions.internal.credential_renewer_factory import select_renewer
from blizzard.runner.subscriptions.internal.subprocess_one_shot_process import SubprocessOneShotProcess
from blizzard.runner.subscriptions.internal.subscription_sampler_factory import select_sampler
from blizzard.runner.subscriptions.internal.usage_http_client import LazyUsageHttpClient
from blizzard.runner.subscriptions.subscription_sampler import ISubscriptionSampler, SubscriptionSource


class SubscriptionBindings:
    """Samplers share ``http_client``; renewers launch over ``children`` under the tool profile ``env``."""

    def __init__(
        self, children: IChildProcesses, http_client: LazyUsageHttpClient, clock: IClock, env: IToolProfile
    ) -> None:
        self._subprocess = SubprocessOneShotProcess(children)
        self._http_client = http_client
        self._clock = clock
        self._env = env

    def sampler(self, source: SubscriptionSource) -> ISubscriptionSampler | None:
        return select_sampler(source, clock=self._clock, http_client=self._http_client)

    def renewer(self, source: SubscriptionSource) -> ICredentialRenewer | None:
        return select_renewer(source, clock=self._clock, subprocess=self._subprocess, env=self._env)


_conforms: type[ISubscriptionBindings] = SubscriptionBindings


def subscription_bindings(
    children: IChildProcesses, http_client: LazyUsageHttpClient, clock: IClock, env: ToolProfileHolder
) -> SubscriptionBindings:
    return SubscriptionBindings(children, http_client, clock, env)
