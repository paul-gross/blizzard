"""Builds the hub's OAuth provider registry from configuration.

One composition-root builder that resolves each provider's ``client_secret_env`` from
the environment (never round-tripped through toml) and validates ``type``/``issuer``
here, at first consumption.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import httpx2

from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.setting_names import SettingConflict, named_secret
from winter_fleet.hub.auth.oauth.internal.github_provider import GithubProvider
from winter_fleet.hub.auth.oauth.internal.oidc_provider import OidcProvider
from winter_fleet.hub.auth.oauth.provider import IOAuthProvider
from winter_fleet.hub.auth.oauth.registry import OAuthProviderRegistry
from winter_fleet.hub.config import ConfigError, OAuthProviderConfig


@collaborator
@dataclass(frozen=True)
class ProviderEntry:
    """One ``[[auth.oauth.provider]]`` entry, resolved to the conformer it names."""

    config: OAuthProviderConfig
    environ: Mapping[str, str]

    @classmethod
    def of(cls, config: OAuthProviderConfig, environ: Mapping[str, str]) -> ProviderEntry:
        kinds: dict[str, type[ProviderEntry]] = {"oidc": OidcEntry, "github": GithubEntry}
        kind = kinds.get(config.type)
        if kind is None:
            raise ConfigError(
                f"[[auth.oauth.provider]] {config.name!r} has unknown type {config.type!r} (known: {sorted(kinds)})"
            )
        return kind(config, environ)

    @classmethod
    def registry(
        cls, providers: Sequence[OAuthProviderConfig], *, environ: Mapping[str, str], http_client: httpx2.Client
    ) -> OAuthProviderRegistry:
        """One provider conformer per configured entry, sharing ``http_client``.

        A misconfigured entry fails here, at boot, naming the offending provider — never
        silently at first login."""
        return OAuthProviderRegistry({e.name: cls.of(e, environ).provider(http_client) for e in providers})

    @property
    def secret(self) -> str:  # ast-grep-ignore: bzh:property-delegates
        try:
            secret = named_secret(self.config.client_secret_env, self.environ)
        except SettingConflict as exc:
            raise ConfigError(f"[[auth.oauth.provider]] {self.config.name!r}: {exc}") from exc
        if secret is None:
            raise ConfigError(
                f"[[auth.oauth.provider]] {self.config.name!r} names client_secret_env "
                f"{self.config.client_secret_env!r}, which is unset"
            )
        return secret

    def provider(self, client: httpx2.Client) -> IOAuthProvider:
        raise NotImplementedError


class OidcEntry(ProviderEntry):
    def provider(self, client: httpx2.Client) -> IOAuthProvider:
        secret = self.secret
        if not self.config.issuer:
            raise ConfigError(f"[[auth.oauth.provider]] {self.config.name!r} is type 'oidc' but carries no issuer")
        return OidcProvider(
            name=self.config.name,
            display_name=self.config.display_name,
            issuer=self.config.issuer,
            client_id=self.config.client_id,
            client_secret=secret,
            http_client=client,
            emails_authoritative=bool(self.config.emails_authoritative),
        )


class GithubEntry(ProviderEntry):
    def provider(self, client: httpx2.Client) -> IOAuthProvider:
        if self.config.emails_authoritative is not None:
            raise ConfigError(
                f"[[auth.oauth.provider]] {self.config.name!r} is type 'github', whose verified emails are always "
                "authoritative; emails_authoritative is an oidc key"
            )
        bases: dict[str, str] = {}
        if self.config.api_base:
            bases = {"web_base": self.config.api_base, "api_base": self.config.api_base}
        return GithubProvider(
            name=self.config.name,
            display_name=self.config.display_name,
            client_id=self.config.client_id,
            client_secret=self.secret,
            http_client=client,
            **bases,
        )
