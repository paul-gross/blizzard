"""Hosting writes a test sets up through the units the domain opens: hosting and a fact under ``hosting_lock()``, and a
runner admitted whole — its identity, first settings, hosting and sealed token in one unit, as an add writes them."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager

from sqlalchemy import Engine

from tests.support.runner_fakes import runner_store_errors
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.runner.hosting.join import RunnerJoin
from winter_fleet.runner.hosting.model import HostedRunnerOp, HostingFact, RunnerAdmission
from winter_fleet.runner.store.internal.host_hosted_runner_store import HostHostedRunnerStore
from winter_fleet.runner.store.internal.host_hub_token_store import HostHubTokenStore
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.internal.host_runner_audit import RunnerAudit
from winter_fleet.runner.store.internal.transactions import RunnerTransactions
from winter_fleet.runner.store.runner_bound import AdmittedRunners, RunnerBoundConnections
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.store.wiring import settings_adapters
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerLockKey, hosting_lock, runner_lock


def host_transactions(connections: RunnerStoreConnections) -> RunnerTransactions:
    """The host's unit-of-work opener over ``connections``."""
    return RunnerTransactions(connections, HostLockStore())


@contextmanager
def locked_unit(
    connections: RunnerStoreConnections, *keys: RunnerLockKey
) -> Generator[LockedRunnerTransaction, None, None]:
    """One host unit declaring ``keys`` — ``hosting_lock()`` when none are named."""
    with host_transactions(connections).begin() as transaction:
        yield transaction.lock_set(keys=keys or (hosting_lock(),))


def host_in_unit(
    connections: RunnerStoreConnections, runner_ids: Sequence[str], hosting: HostingFact
) -> tuple[str, ...]:
    """Host ``runner_ids`` as the host file's start does; the ones hosted."""
    with locked_unit(connections) as unit:
        return HostHostedRunnerStore(connections).host(runner_ids, hosting, alongside=(), transaction=unit)


def append_hosted_fact(
    connections: RunnerStoreConnections, runner_id: str, op: HostedRunnerOp, hosting: HostingFact
) -> None:
    """Append one fact about a hosted runner under ``hosting_lock()``."""
    with locked_unit(connections) as unit:
        HostHostedRunnerStore(connections).append_fact(runner_id, op, hosting, transaction=unit)


def admit_runner(engine: Engine, admission: RunnerAdmission, token: SealedValue, clock: IClock) -> None:
    """Write what an add admits for ``admission``'s runner, in one unit under the hosting lock and its runner's."""
    runner_id = admission.identity.runner_id
    connections = RunnerStoreConnections(engine, runner_store_errors())
    identity, settings = settings_adapters(RunnerBoundConnections(engine, runner_store_errors(), runner_id), clock)
    with locked_unit(connections, hosting_lock(), runner_lock(runner_id)) as unit:
        named = RunnerAudit(connections).named_runners(transaction=unit)
        identity.record_runner_identity(admission.identity, transaction=unit)
        settings.create_admitted(admission, transaction=unit)
        HostHostedRunnerStore(connections).host([runner_id], admission.hosting(), alongside=named, transaction=unit)
        HostHubTokenStore(connections).seal_if_absent(runner_id, token, at=admission.at, transaction=unit)


def runner_join(engine: Engine, clock: IClock) -> RunnerJoin:
    """The domain's join of a runner over ``engine``'s host store."""
    connections = RunnerStoreConnections(engine, runner_store_errors())
    return RunnerJoin(
        transactions=host_transactions(connections),
        admitted=AdmittedRunners(
            lambda runner_id: settings_adapters(RunnerBoundConnections(engine, runner_store_errors(), runner_id), clock)
        ),
        hosted=HostHostedRunnerStore(connections),
        stored_names=RunnerAudit(connections),
        hub_tokens=HostHubTokenStore(connections),
    )
