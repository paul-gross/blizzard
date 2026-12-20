"""The composition root's small builders: the credential-renewal pass it wires and the held set a workspace's pool
reads host-wide."""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from tests.support.child_launch import CHILDREN, tool_env
from winter_fleet.foundation.clock import IClock, SystemClock
from winter_fleet.runner.config import SubscriptionDeclaration
from winter_fleet.runner.environments.repository import EnvBinding, HostEnvBinding
from winter_fleet.runner.host_records_live import credential_renewal_pass, pool_held_ids
from winter_fleet.runner.hosting.names import RecordedName
from winter_fleet.runner.subscriptions.internal.anthropic_credential_renewer import AnthropicCredentialRenewer
from winter_fleet.runner.subscriptions.internal.openai_credential_renewer import OpenAICredentialRenewer
from winter_fleet.runner.subscriptions.internal.subprocess_one_shot_process import SubprocessOneShotProcess
from winter_fleet.runner.subscriptions.internal.subscription_bindings import SubscriptionBindings
from winter_fleet.runner.subscriptions.internal.usage_http_client import LazyUsageHttpClient
from winter_fleet.runner.subscriptions.subscription_sampler import PROVIDER_ANTHROPIC, PROVIDER_OPENAI
from winter_fleet.runner.transactions import RunnerReadTransaction

_NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)


def _bindings(clock: IClock) -> SubscriptionBindings:
    return SubscriptionBindings(SubprocessOneShotProcess(CHILDREN), LazyUsageHttpClient(), clock, tool_env())


def test_the_renewal_pass_pairs_each_renewable_subscription_with_its_slug_cadence_renewer_and_clock() -> None:
    clock = SystemClock()
    stores: Any = SimpleNamespace(external_usage=object())
    declarations = (
        SubscriptionDeclaration(slug="claude", name="Claude", provider=PROVIDER_ANTHROPIC),
        SubscriptionDeclaration(
            slug="gpt",
            name="GPT",
            provider=PROVIDER_OPENAI,
            credentials_path="/creds/auth.json",
            sample_interval_seconds=77,
        ),
    )

    built = credential_renewal_pass(declarations, stores.external_usage, clock, bindings=_bindings(clock))

    assert built is not None
    claude, gpt = built.subscriptions
    assert isinstance(claude.renewer, AnthropicCredentialRenewer)
    assert (gpt.slug, gpt.sample_interval_seconds) == ("gpt", 77)
    assert isinstance(gpt.renewer, OpenAICredentialRenewer)
    assert built.renewals is stores.external_usage
    assert built.clock is clock


def test_a_host_whose_providers_bind_no_renewer_builds_no_renewal_pass() -> None:
    stores: Any = SimpleNamespace(external_usage=object())
    declarations = (SubscriptionDeclaration(slug="mystery", name="Mystery", provider="some-unshipped-provider"),)

    built = credential_renewal_pass(
        declarations, stores.external_usage, SystemClock(), bindings=_bindings(SystemClock())
    )
    assert built is None


class _Audit:
    """Held bindings of two runners, one environment held by both rows and one free of the other workspace."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def connect(self) -> AbstractContextManager[Any]:
        raise NotImplementedError

    def read_transaction(self) -> AbstractContextManager[Any]:
        raise NotImplementedError

    def named_runners(self, *, transaction: RunnerReadTransaction | None = None) -> tuple[str, ...]:
        raise NotImplementedError

    def recorded_names(self) -> dict[str, RecordedName]:
        raise NotImplementedError

    def unhosted_runners(self) -> tuple[str, ...]:
        raise NotImplementedError

    def held_workspace_bindings(self, workspace_id: str) -> list[EnvBinding]:
        self.asked.append(workspace_id)
        return [_binding("e2"), _binding("e1"), _binding("e2")]

    def held_workspace_bindings_with_runner(self, workspace_id: str) -> list[HostEnvBinding]:
        raise NotImplementedError


def _binding(environment_id: str) -> EnvBinding:
    return EnvBinding(chunk_id="c", environment_id=environment_id, workdir="/w", bound_at=_NOW)


def test_the_pool_held_set_is_every_runners_held_environment_once_in_the_order_first_held() -> None:
    audit = _Audit()

    held = pool_held_ids(audit, "ws_a")

    assert held() == ["e2", "e1"]
    assert audit.asked == ["ws_a"]


def test_the_pool_held_set_is_read_afresh_on_every_call() -> None:
    audit = _Audit()
    held = pool_held_ids(audit, "ws_a")

    held()
    held()

    assert audit.asked == ["ws_a", "ws_a"]
