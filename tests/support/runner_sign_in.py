"""A runner host's sign-in as a test sets it, through the registry's test override seam.

The hub's auth mode, the federation settings and the session secret are replaced in the graph an app serves from, so
the human lane's gates and the served shell's gate judge a request by them; whether the hub gates the lane is read at
each request, so a test may flip it after the app is built."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from tests.support.registry_overrides import owned_ref
from winter_fleet.foundation.registry.internal.overrides import OverrideSet
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.runner.api.app_roles import SessionSecret
from winter_fleet.runner.api.federation import FederationSettings
from winter_fleet.runner.auth.hub_auth_mode import IHubAuthMode
from winter_fleet.runner.auth.session import CookieNames
from winter_fleet.runner.config import RunnerConfig


@dataclass
class SignIn:
    """Whether the hub gates the human lane, the client id the session cookies are named by, and the secret sessions
    are signed with."""

    client_id: str
    gated: bool = True
    secret: bytes = b"test-runner-session-secret"

    @property
    def names(self) -> CookieNames:
        return CookieNames(self.client_id)

    def enabled(self) -> bool:
        return self.gated

    def overrides(self, registry: RecordingRegistry) -> OverrideSet:
        """The replacements serving this sign-in in ``registry``."""
        replaced = OverrideSet(registry)
        replaced.replace_value(owned_ref(registry, IHubAuthMode), self)
        replaced.replace_factory(owned_ref(registry, FederationSettings | None), self._federation_factory())
        replaced.replace_value(owned_ref(registry, SessionSecret), SessionSecret(self.secret))
        return replaced

    def _federation_factory(self) -> Callable[[RunnerConfig], FederationSettings | None]:
        sign_in = self

        def federation(config: RunnerConfig) -> FederationSettings | None:
            return FederationSettings(
                public_origins=config.public_origins,
                hub_url=config.hub_url,
                client=_Client(sign_in.client_id),
                role_policy=config.role_policy,
            )

        return federation


@dataclass(frozen=True)
class _Client:
    """A sign-in client fixed at one id."""

    id: str

    def client_id(self) -> str | None:
        return self.id

    def session_client_id(self) -> str | None:
        return self.id


def ungated(registry: RecordingRegistry) -> OverrideSet:
    """A hub offering no IdP surface, so the human lane is open and no probe reaches the hub."""
    return SignIn("unused", gated=False).overrides(registry)
