"""The subscription samplers' HTTP clients: the host's one shared client, and a probing command's own."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx2

__all__ = ["IUsageClientFactory", "LazyUsageHttpClient", "OwnedUsageClient", "UsageClientSource"]


class LazyUsageHttpClient:
    """One ``httpx2.Client`` every declared subscription's sampler shares, built only when a sample first runs — a
    host with no live subscription opens no connection pool. It is the zero-arg provider shape every sampler's
    ``http_client`` expects, and ``close`` is safe whether or not a client was built."""

    def __init__(self) -> None:
        self._client: httpx2.Client | None = None

    @property
    def built_client(self) -> httpx2.Client | None:
        """The shared client, or ``None`` while no sample has built it."""
        return self._client

    def __call__(self) -> httpx2.Client:
        if self._client is None:
            self._client = httpx2.Client()
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


@dataclass(frozen=True)
class OwnedUsageClient:
    """One command's sampling client, in the zero-arg provider shape every sampler's ``http_client`` expects. Its
    owner closes it."""

    client: httpx2.Client

    def __call__(self) -> httpx2.Client:
        return self.client


class IUsageClientFactory(Protocol):
    """Builds one HTTP client."""

    def __call__(self) -> httpx2.Client: ...


@dataclass(frozen=True)
class UsageClientSource:
    """Builds the HTTP client a probing command owns and closes with its container."""

    open: IUsageClientFactory
