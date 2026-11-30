"""The runner app's roles over shared types: each a key of its own, so none registers under ``httpx2.Client``,
``bytes`` or ``IMonotonicClock``; and what an app built without a host root lends its graph — its live runner registry,
and each served runner's lent collaborators."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx2

from blizzard.foundation.clock import IMonotonicClock
from blizzard.foundation.roles import dto
from blizzard.runner.api.wiring import HostRunnerRegistry
from blizzard.runner.config import RunnerConfig
from blizzard.runner.hub.client import ITokenIdentityReader
from blizzard.runner.hub.held_token import ICurrentHubToken
from blizzard.runner.hub.identity import IIdentityOnContact
from blizzard.runner.stores import IRunnerBinding, RunnerReadStores

if TYPE_CHECKING:
    from blizzard.runner.loop_wiring import RunnerStepper
    from blizzard.runner.settings.authoring import RunnerSettingsAuthoring
    from blizzard.runner.settings_reader import RunnerSettingsReader


@dataclass(frozen=True)
class AppHubClient:
    """The app's unauthenticated hub client."""

    client: httpx2.Client


@dto
@dataclass(frozen=True)
class SessionSecret:
    """The secret the app signs its session cookies with."""

    value: bytes = field(repr=False)


@dataclass(frozen=True)
class HubRetryClock:
    """The monotonic clock the app's hub retries are scheduled on, keyed apart from the host's own."""

    clock: IMonotonicClock


@dataclass(frozen=True)
class BorrowedRunners:
    """The live runner registry an app built without a host root serves, lent to its graph."""

    runners: HostRunnerRegistry


@dataclass(frozen=True)
class BorrowedRunner:
    """What an app built without a host root lends one served runner's child from that runner's seams: its stores,
    binding, settings services, stepper, own config, hub proxy client, and the identity check, token-identity reader
    and hub token its hub forwards run under; each ``None`` when its seams hold none."""

    stores: RunnerReadStores | None
    binding: IRunnerBinding | None
    settings_reader: RunnerSettingsReader | None
    settings_authoring: RunnerSettingsAuthoring | None
    stepper: RunnerStepper | None
    config: RunnerConfig | None
    hub_proxy_client: httpx2.Client | None
    identity_check: IIdentityOnContact | None
    token_identity: ITokenIdentityReader | None
    hub_token: ICurrentHubToken | None


@dto
@dataclass(frozen=True)
class ServedRunnerConfig:
    """A runner's own configuration, under the id its stores are bound to — keyed apart from the host's
    ``RunnerConfig``, which a runner child never resolves for its per-runner data."""

    config: RunnerConfig


@dataclass(frozen=True)
class ArchivedTranscriptClient:
    """A runner's authenticated hub client for archived-transcript reads."""

    client: httpx2.Client


@dataclass(frozen=True)
class HubProxyClient:
    """A runner's authenticated hub client for forwarded routes."""

    client: httpx2.Client
