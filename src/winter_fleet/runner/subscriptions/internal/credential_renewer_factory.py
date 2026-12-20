"""Selects the renewer binding for one declared provider subscription.

A ``provider -> binding`` map, confined to ``internal/`` (``bzh:dependency-inversion``),
beside :func:`~winter_fleet.runner.subscriptions.internal.subscription_sampler_factory.select_sampler`.
An unknown provider selects ``None`` — declared, but with no renewal
binding, which keeps today's read-only behaviour exactly."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.process.child_env import IToolProfile
from winter_fleet.runner.subscriptions.credential_renewer import ICredentialRenewer
from winter_fleet.runner.subscriptions.internal.anthropic_credential_renewer import AnthropicCredentialRenewer
from winter_fleet.runner.subscriptions.internal.openai_credential_renewer import OpenAICredentialRenewer
from winter_fleet.runner.subscriptions.one_shot_process import IOneShotProcess
from winter_fleet.runner.subscriptions.subscription_sampler import (
    PROVIDER_ANTHROPIC,
    PROVIDER_OPENAI,
    SubscriptionSource,
)


def select_renewer(
    declaration: SubscriptionSource,
    *,
    clock: IClock,
    subprocess: IOneShotProcess,
    env: IToolProfile,
) -> ICredentialRenewer | None:
    """The renewer ``declaration.provider`` binds to, launching under the tool profile ``env``, or ``None`` for
    an unknown provider."""
    if declaration.provider == PROVIDER_OPENAI:
        return OpenAICredentialRenewer(
            credentials_path=declaration.credentials_path, subprocess=subprocess, env=env, clock=clock
        )
    if declaration.provider == PROVIDER_ANTHROPIC:
        return AnthropicCredentialRenewer(
            credentials_path=declaration.credentials_path, subprocess=subprocess, env=env, clock=clock
        )
    return None
