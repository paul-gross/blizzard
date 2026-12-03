"""The runner app's roles over shared types: each a key of its own, so none registers under ``httpx2.Client``,
``bytes`` or ``IMonotonicClock``; and what an app built without a host root lends its graph — its live runner registry,
and what each served runner carries; the view a host read takes of each served runner; and the host's served
workspaces and declared subscriptions, each read at each call."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx2

from blizzard.foundation.clock import IMonotonicClock
from blizzard.foundation.roles import collaborator, dto
from blizzard.runner.api.wiring import HostRunnerRegistry, ServedWorkspace
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.environments.repository import IReadEnvironmentRepository
from blizzard.runner.host_config import HaltedRunner
from blizzard.runner.hub.identity import ICurrentIdentityVerdict
from blizzard.runner.status.view import RunnerStatusService

if TYPE_CHECKING:
    pass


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


@dto
@dataclass(frozen=True)
class ServedRunnerConfig:
    """A runner's own configuration, under the id its stores are bound to — keyed apart from the host's
    ``RunnerConfig``, which a runner child never resolves for its per-runner data."""

    config: RunnerConfig


@dataclass(frozen=True)
class ServedRunnerView:
    """What a host read takes of one served runner: its own config, and its identity verdict, status service and
    environments' reads, each ``None`` on a runner built without it."""

    config: RunnerConfig
    verdict: ICurrentIdentityVerdict | None
    status: RunnerStatusService | None
    environments: IReadEnvironmentRepository | None


@dto
@dataclass(frozen=True)
class ServedRunnerName:
    """A served runner as a host read names it — its id and name, never its child or what it lends."""

    runner_id: str
    name: str


@dto
@dataclass(frozen=True)
class ServedRunnerViews:
    """The host's runners from one read of its registry: each served runner beside its view, and those it holds
    halted."""

    served: tuple[tuple[ServedRunnerName, ServedRunnerView], ...]
    halted: tuple[HaltedRunner, ...]


@collaborator
@dataclass(frozen=True)
class HostServedWorkspaces:
    """The workspaces the host serves, read at each call, so one the host tick creates or retires is served from the
    next tick."""

    read: Callable[[], tuple[ServedWorkspace, ...]]

    def current(self) -> tuple[ServedWorkspace, ...]:
        return self.read()


@collaborator
@dataclass(frozen=True)
class HostDeclaredSubscriptions:
    """The subscriptions the host declares, read at each call."""

    read: Callable[[], Sequence[SubscriptionDeclaration]]

    def current(self) -> tuple[SubscriptionDeclaration, ...]:
        return tuple(self.read())


@dataclass(frozen=True)
class ArchivedTranscriptClient:
    """A runner's authenticated hub client for archived-transcript reads."""

    client: httpx2.Client


@dataclass(frozen=True)
class HubProxyClient:
    """A runner's authenticated hub client for forwarded routes."""

    client: httpx2.Client
