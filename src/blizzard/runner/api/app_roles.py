"""The runner app's roles over shared types: each a key of its own, so none registers under ``httpx2.Client``,
``bytes`` or ``IMonotonicClock``; and what an app built without a host root lends its graph — its live runner registry,
and each served runner's stores and binding."""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx2

from blizzard.foundation.clock import IMonotonicClock
from blizzard.foundation.roles import dto
from blizzard.runner.api.wiring import HostRunnerRegistry
from blizzard.runner.stores import IRunnerBinding, RunnerReadStores


@dataclass(frozen=True)
class AppHubClient:
    """The unauthenticated hub client the app's auth-mode and JWKS reads use."""

    client: httpx2.Client


@dto
@dataclass(frozen=True)
class SessionSecret:
    """The secret the app signs its session cookies with."""

    value: bytes = field(repr=False)


@dataclass(frozen=True)
class HubRetryClock:
    """The monotonic clock the hub proxy's retry schedule reads, beside the host's own."""

    clock: IMonotonicClock


@dataclass(frozen=True)
class BorrowedRunners:
    """The live runner registry an app built without a host root serves, lent to its graph."""

    runners: HostRunnerRegistry


@dataclass(frozen=True)
class BorrowedRunner:
    """One served runner's stores and binding an app built without a host root lends that runner's child; either
    ``None`` when its seams hold none."""

    stores: RunnerReadStores | None
    binding: IRunnerBinding | None


@dataclass(frozen=True)
class ArchivedTranscriptClient:
    """A runner's authenticated hub client its archived-transcript reads use."""

    client: httpx2.Client


@dataclass(frozen=True)
class HubProxyClient:
    """A runner's authenticated hub client its route forwards and attachment stage checks use."""

    client: httpx2.Client
