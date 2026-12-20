"""RETENTION — prune every append-only observation/report lane once per floor, so none grows without bound."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.hub.outbound_buffer import IWriteOutboundRepository
from winter_fleet.runner.leases.execution_observation import IWriteExecutionObservationRepository
from winter_fleet.runner.leases.liveness import IWriteLeaseLivenessRepository
from winter_fleet.runner.leases.worker_stdout import IWorkerStdoutFiles
from winter_fleet.runner.throttle.usage_limits import (
    IWriteRunnerUsageLimitRepository,
    IWriteSubscriptionUsageLimitRepository,
)
from winter_fleet.runner.usage.repository import IWriteExternalUsageRepository

_log = get_logger("winter_fleet.runner.loop")

#: The ``[retention]`` windows, in days, each store lane's prunable rows outlive — host settings, each defaulting to
#: the window the store held before it was one.
DEFAULT_OUTBOUND_RETENTION_DAYS = 7
DEFAULT_HEARTBEAT_RETENTION_DAYS = 1
DEFAULT_EXECUTION_OBSERVATION_RETENTION_DAYS = 1
DEFAULT_USAGE_SAMPLE_RETENTION_DAYS = 1
DEFAULT_CREDENTIAL_RENEWAL_RETENTION_DAYS = 1


class RetentionConfig(Protocol):
    @property
    def worker_stdout_retention_days(self) -> int: ...
    @property
    def outbound_retention_days(self) -> int: ...
    @property
    def heartbeat_retention_days(self) -> int: ...
    @property
    def execution_observation_retention_days(self) -> int: ...
    @property
    def usage_sample_retention_days(self) -> int: ...
    @property
    def credential_renewal_retention_days(self) -> int: ...


class RetentionFloor(Protocol):
    """The cross-tick floor gating the pass (`loop.retention_floor.RetentionPasses` satisfies it)."""

    def due(self, now: datetime) -> bool: ...
    def record(self, now: datetime) -> None: ...


class RetentionStores(Protocol):
    @property
    def outbound(self) -> IWriteOutboundRepository: ...
    @property
    def liveness(self) -> IWriteLeaseLivenessRepository: ...
    @property
    def usage_limits(self) -> IWriteRunnerUsageLimitRepository: ...
    @property
    def execution_observations(self) -> IWriteExecutionObservationRepository: ...


class RetentionHostStores(Protocol):
    @property
    def external_usage(self) -> IWriteExternalUsageRepository: ...
    @property
    def usage_limits(self) -> IWriteSubscriptionUsageLimitRepository: ...


class RetentionContext(Protocol):
    @property
    def config(self) -> RetentionConfig: ...
    @property
    def stores(self) -> RetentionStores: ...
    @property
    def host_stores(self) -> RetentionHostStores: ...
    @property
    def worker_files(self) -> IWorkerStdoutFiles: ...
    @property
    def retention_passes(self) -> RetentionFloor | None: ...
    @property
    def clock(self) -> IClock: ...


@dataclass(frozen=True)
class RetentionPrune:
    """Each lane's own retention contract lives at its own method (the store's ``prune_outbound`` and its siblings,
    or the filesystem sweep of ``IWorkerStdoutFiles.sweep``); the window each prunes past is the host's setting,
    read from ``ctx.config`` at each pass — only the usage-limit lanes keep their store's pinned window. Gated by
    ``RetentionPasses.due`` — ``bzh:probe-gated-pass``'s floor-only form."""

    ctx: RetentionContext

    def run(self) -> None:
        """One prune per lane, each isolated: one lane's failure must not skip the others, and this step gates
        nothing else in the tick either way."""
        ctx = self.ctx
        now = ctx.clock.now()
        passes = ctx.retention_passes
        if passes is not None and not passes.due(now):
            return
        config = ctx.config
        lanes: tuple[tuple[str, Callable[[], int]], ...] = (
            (
                "outbound buffer",
                lambda: ctx.stores.outbound.prune_outbound(
                    now=now, retention=timedelta(days=config.outbound_retention_days)
                ),
            ),
            (
                "heartbeat",
                lambda: ctx.stores.liveness.prune_heartbeats(
                    now=now, retention=timedelta(days=config.heartbeat_retention_days)
                ),
            ),
            (
                "execution observation",
                lambda: ctx.stores.execution_observations.prune_execution_observations(
                    now=now, retention=timedelta(days=config.execution_observation_retention_days)
                ),
            ),
            (
                "external usage sample",
                lambda: ctx.host_stores.external_usage.prune_external_usage_samples(
                    now=now, retention=timedelta(days=config.usage_sample_retention_days)
                ),
            ),
            (
                "credential renewal",
                lambda: ctx.host_stores.external_usage.prune_credential_renewals(
                    now=now, retention=timedelta(days=config.credential_renewal_retention_days)
                ),
            ),
            ("subscription usage limit", lambda: ctx.host_stores.usage_limits.prune_usage_limits(now=now)),
            ("runner usage limit", lambda: ctx.stores.usage_limits.prune_usage_limits(now=now)),
            (
                "worker stdout",
                lambda: ctx.worker_files.sweep(now=now, retention=timedelta(days=config.worker_stdout_retention_days)),
            ),
        )
        for label, prune in lanes:
            try:
                prune()
            except Exception as exc:  # one lane's prune failure must not skip the others
                _log.warning("retention prune failed", lane=label, detail=str(exc))
        # Every lane was attempted, whatever its outcome: a lane that raised retries at the next floor.
        if passes is not None:
            passes.record(now)
