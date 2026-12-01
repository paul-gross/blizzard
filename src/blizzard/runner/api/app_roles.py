"""The runner app's roles over shared types: each a key of its own, so none registers under ``httpx2.Client``,
``bytes`` or ``IMonotonicClock``; and what an app built without a host root lends its graph — its live runner registry,
and what each served runner's seams hold; the view a host read takes of each served runner; and the host's served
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
from blizzard.runner.harness.health_cache import IReadHarnessHealth
from blizzard.runner.harness.registry import IHarnessRegistry
from blizzard.runner.host_config import HaltedRunner
from blizzard.runner.hub.client import ITokenIdentityReader
from blizzard.runner.hub.held_token import ICurrentHubToken
from blizzard.runner.hub.identity import ICurrentIdentityVerdict, ICurrentRunnerIdentity, IIdentityOnContact
from blizzard.runner.leases.activity import LocalLeaseService
from blizzard.runner.leases.asks import AskService
from blizzard.runner.leases.liveness import LeaseLivenessService
from blizzard.runner.leases.session import LeaseSessionService
from blizzard.runner.lifecycle.judgement.git_commit_declaration import GitCommitDeclarationService
from blizzard.runner.lifecycle.takeover import TakeoverService
from blizzard.runner.operator.attachments import AttachmentService
from blizzard.runner.operator.requeue import RequeueService
from blizzard.runner.selftest.service import SelfTestService
from blizzard.runner.status.view import RunnerStatusService
from blizzard.runner.stores import IRunnerBinding, RunnerReadStores
from blizzard.runner.throttle.floor_clear import RunnerFloorClearService
from blizzard.runner.throttle.pause import PauseService
from blizzard.runner.tracing.replay import LeaseTraceReplay
from blizzard.runner.tracing.status import LeaseTraceStatusReader
from blizzard.runner.transcripts.service import TranscriptService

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
    """What an app built without a host root lends one served runner's child from that runner's seams, each field
    ``None`` when its seams hold none — the child resolves its services over these, never the seams themselves."""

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
    identity_verdict: ICurrentIdentityVerdict | None
    status: RunnerStatusService | None
    environments: IReadEnvironmentRepository | None
    leases: LocalLeaseService | None
    transcripts: TranscriptService | None
    attachments: AttachmentService | None
    git_commit_declarations: GitCommitDeclarationService | None
    asks: AskService | None
    lease_liveness: LeaseLivenessService | None
    lease_sessions: LeaseSessionService | None
    identity: ICurrentRunnerIdentity | None
    trace_status: LeaseTraceStatusReader | None
    trace_replay: LeaseTraceReplay | None
    pause: PauseService | None
    floor_clears: RunnerFloorClearService | None
    takeover: TakeoverService | None
    requeue: RequeueService | None
    selftests: SelfTestService | None
    harnesses: IHarnessRegistry | None
    harness_health: IReadHarnessHealth | None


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
    """A served runner as a host read names it — its id and name, never its child or seams."""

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
