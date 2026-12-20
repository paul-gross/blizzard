"""Each runner child owns one set of store adapters, and every port, bundle field and runner reference is that object."""

from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from tests.support.served_host_root import served_host_root
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.runner.auth.tokens import IReadTokenRepository, IWriteTokenRepository
from winter_fleet.runner.environments.recovery import IReadBindingRecoveryRepository, IWriteBindingRecoveryRepository
from winter_fleet.runner.environments.repository import IReadEnvironmentRepository, IWriteEnvironmentRepository
from winter_fleet.runner.harness.selftest_result import IReadSelfTestResultRepository, IWriteSelfTestResultRepository
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hub.identity import IReadRunnerIdentityRepository, IRunnerIdentityStore
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository, IWriteOutboundRepository
from winter_fleet.runner.hub.served_projects import IReadServedProjectsRepository, IWriteServedProjectsRepository
from winter_fleet.runner.leases.asks import IReadAskRepository, IWriteAskRepository
from winter_fleet.runner.leases.elicitation import IReadElicitationRepository, IWriteElicitationRepository
from winter_fleet.runner.leases.escalations import IReadEscalationRepository, IWriteEscalationRepository
from winter_fleet.runner.leases.execution_observation import (
    IReadExecutionObservationRepository,
    IWriteExecutionObservationRepository,
)
from winter_fleet.runner.leases.git_commit_declaration import IReadGitCommitDeclarationRepository
from winter_fleet.runner.leases.liveness import IReadLeaseLivenessRepository, IWriteLeaseLivenessRepository
from winter_fleet.runner.leases.operator_requests import (
    IReadAttachmentRepository,
    IReadRequeueRepository,
    IWriteAttachmentRepository,
    IWriteRequeueRepository,
)
from winter_fleet.runner.leases.overload import IReadOverloadRepository, IWriteOverloadRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository, IWriteLeaseRecordRepository
from winter_fleet.runner.leases.resume_intent import IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository
from winter_fleet.runner.leases.session import IReadLeaseSessionRepository, IWriteLeaseSessionRepository
from winter_fleet.runner.lifecycle.judgement.checks import IReadCheckRepository, IWriteCheckRepository
from winter_fleet.runner.lifecycle.judgement.git_commit_declaration import IWriteGitCommitDeclarationRepository
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository, IWriteTakeoverRepository
from winter_fleet.runner.settings.ports import IReadRunnerSettings, IWriteRunnerSettings
from winter_fleet.runner.store.runner_bound import RunnerBoundConnections
from winter_fleet.runner.stores import RunnerStores
from winter_fleet.runner.throttle.pause import IReadPauseRepository, IWritePauseRepository
from winter_fleet.runner.throttle.usage_limits import IReadRunnerUsageLimitRepository, IWriteRunnerUsageLimitRepository
from winter_fleet.runner.tracing.repository import IReadLeaseTraces, IWriteLeaseTraces
from winter_fleet.runner.transactions import IRunnerLockOwner, IRunnerTransactions
from winter_fleet.runner.transcripts.invocation_boundaries import (
    IReadInvocationBoundaryRepository,
    IWriteInvocationBoundaryRepository,
)
from winter_fleet.runner.transcripts.ledger import IReadTranscriptLedgerRepository, IWriteTranscriptLedgerRepository
from winter_fleet.runner.usage.repository import (
    IReadUsageRepository,
    IWriteUsageRepository,
)

#: Each ``RunnerStores`` field's ports: every one a child must resolve to the field's own object.
_PORTS: dict[str, tuple[type[Any], ...]] = {
    "lease_record": (IReadChunkLeaseRepository, IWriteLeaseRecordRepository),
    "session": (IReadLeaseSessionRepository, IWriteLeaseSessionRepository),
    "liveness": (IReadLeaseLivenessRepository, IWriteLeaseLivenessRepository),
    "resume_intent": (IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository),
    "environments": (IReadEnvironmentRepository, IWriteEnvironmentRepository),
    "binding_recovery": (IReadBindingRecoveryRepository, IWriteBindingRecoveryRepository),
    "transcript_ledger": (IReadTranscriptLedgerRepository, IWriteTranscriptLedgerRepository),
    "tokens": (IReadTokenRepository, IWriteTokenRepository),
    "outbound": (IReadOutboundRepository, IWriteOutboundRepository),
    "overload": (IReadOverloadRepository, IWriteOverloadRepository),
    "asks": (IReadAskRepository, IWriteAskRepository),
    "pause": (IReadPauseRepository, IWritePauseRepository),
    "identity": (IReadRunnerIdentityRepository, IRunnerIdentityStore),
    "settings": (IReadRunnerSettings, IWriteRunnerSettings),
    "served_projects": (IReadServedProjectsRepository, IWriteServedProjectsRepository),
    "takeover": (IReadTakeoverRepository, IWriteTakeoverRepository),
    "requeue": (IReadRequeueRepository, IWriteRequeueRepository),
    "escalations": (IReadEscalationRepository, IWriteEscalationRepository),
    "usage": (IReadUsageRepository, IWriteUsageRepository),
    "attachments": (IReadAttachmentRepository, IWriteAttachmentRepository),
    "git_commit_declarations": (IReadGitCommitDeclarationRepository, IWriteGitCommitDeclarationRepository),
    "transactions": (IRunnerTransactions, IRunnerLockOwner),
    "checks": (IReadCheckRepository, IWriteCheckRepository),
    "elicitations": (IReadElicitationRepository, IWriteElicitationRepository),
    "invocation_boundaries": (IReadInvocationBoundaryRepository, IWriteInvocationBoundaryRepository),
    "selftest_results": (IReadSelfTestResultRepository, IWriteSelfTestResultRepository),
    "lease_traces": (IReadLeaseTraces, IWriteLeaseTraces),
    "usage_limits": (IReadRunnerUsageLimitRepository, IWriteRunnerUsageLimitRepository),
    "execution_observations": (IReadExecutionObservationRepository, IWriteExecutionObservationRepository),
}


@pytest.fixture
def _child(tmp_path: Path) -> Iterator[tuple[RunnerProcess, OwnedChild]]:
    with served_host_root(tmp_path) as (_, root, config):
        yield root.runners.open_composed(BuiltRunner("rn_000a", config))


def test_every_bundle_field_has_its_ports_listed() -> None:
    assert set(_PORTS) == {each.name for each in fields(RunnerStores)}


def test_every_runner_port_is_the_bundles_own_object(_child: tuple[RunnerProcess, OwnedChild]) -> None:
    _, child = _child
    stores = child.resolver.get(RunnerStores)
    strays = [
        f"{port.__name__} is not stores.{name}"
        for name, ports in _PORTS.items()
        for port in ports
        if child.resolver.get(port) is not getattr(stores, name)
    ]
    assert strays == []


def test_the_childs_connections_are_bound_to_its_runner(_child: tuple[RunnerProcess, OwnedChild]) -> None:
    runner, child = _child
    assert child.resolver.get(RunnerBoundConnections).bound_runner_id() == runner.runner_id
