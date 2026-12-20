"""Real runner units over a test's store: a write a test makes straight on a settings or record adapter runs on a
unit that locks the key the adapter checks, and a domain caller a test builds opens its units over the same
connections."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.hub.identity import IRunnerIdentityStore
from winter_fleet.runner.hub.served_projects import IWriteServedProjectsRepository, ServedProject
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from winter_fleet.runner.store.internal.transactions import RunnerBoundTransactions
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.throttle.pause import IWritePauseRepository, PauseService
from winter_fleet.runner.transactions import (
    LockedRunnerTransaction,
    RunnerLockKey,
    host_records_lock,
    host_settings_lock,
    runner_lock,
)


def connections_of(adapter: object) -> RunnerStoreConnections:
    """The connections a settings or record adapter writes through."""
    connections = vars(adapter)["_store"]
    assert isinstance(connections, RunnerStoreConnections)
    return connections


def transactions_over(adapter: object) -> RunnerBoundTransactions:
    """The opener over ``adapter``'s connections, taking real lock rows."""
    return RunnerBoundTransactions(connections_of(adapter), HostLockStore())


def bound_runner_id(settings: object) -> str:
    """The runner a runner settings adapter is bound to."""
    return connections_of(settings).bound_runner_id()


@contextmanager
def locked_unit(adapter: object, *keys: RunnerLockKey) -> Generator[LockedRunnerTransaction]:
    """A unit over ``adapter``'s connections locking ``keys``, committed when the block exits cleanly."""
    with transactions_over(adapter).begin() as unit:
        yield unit.lock_set(keys=keys)


def runner_settings_unit(settings: object) -> AbstractContextManager[LockedRunnerTransaction]:
    """A unit locking the key of the runner ``settings`` is bound to."""
    return locked_unit(settings, runner_lock(bound_runner_id(settings)))


def host_settings_unit(settings: object) -> AbstractContextManager[LockedRunnerTransaction]:
    """A unit locking the host settings key."""
    return locked_unit(settings, host_settings_lock())


def pause_service_over(
    pause: IWritePauseRepository, clock: IClock, *, events: IRunnerEventPublisher | None = None
) -> PauseService:
    """A :class:`PauseService` whose units open over ``pause``'s connections and lock the runner they are bound to."""
    transactions = transactions_over(pause)
    return PauseService(pause, transactions, transactions, clock, events=events)


def record_kind_of(records: object) -> RecordKind:
    """The kind a host record adapter writes."""
    if isinstance(records, HostWorkspaceStore):
        return RecordKind.WORKSPACE
    assert isinstance(records, HostSubscriptionStore)
    return RecordKind.SUBSCRIPTION


def host_records_unit(records: object) -> AbstractContextManager[LockedRunnerTransaction]:
    """A unit locking the key of the kind ``records`` writes."""
    return locked_unit(records, host_records_lock(record_kind_of(records)))


class AnswerStore(IWriteServedProjectsRepository, IRunnerIdentityStore, Protocol):
    """A store holding both writes of a served-projects answer."""


def record_served_answer(store: AnswerStore, projects: Sequence[ServedProject], *, at: datetime) -> None:
    """Record the hub's served-projects answer as the registration step does: the answer's rows and the identity row's
    marker in one unit over ``store``'s connections."""
    with transactions_over(store).begin() as unit:
        store.record_served_projects(projects, at=at, transaction=unit)
        store.record_projects_answered(at, transaction=unit)
