"""Each runner child owns one set of store adapters, and every port, bundle field and runner reference is that object."""

from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.runner.auth.tokens import IReadTokenRepository, IWriteTokenRepository
from blizzard.runner.composition import RunnerProcess, build_host_process
from blizzard.runner.config import RunnerConfig
from blizzard.runner.environments.repository import IReadEnvironmentRepository, IWriteEnvironmentRepository
from blizzard.runner.harness.selftest_result import IReadSelfTestResultRepository, IWriteSelfTestResultRepository
from blizzard.runner.host_config import BuiltRunner
from blizzard.runner.host_layout import HostLayout
from blizzard.runner.host_root import HostRoot
from blizzard.runner.hub.identity import IReadRunnerIdentityRepository, IRunnerIdentityStore
from blizzard.runner.hub.outbound_buffer import IReadOutboundRepository, IWriteOutboundRepository
from blizzard.runner.hub.served_projects import IReadServedProjectsRepository, IWriteServedProjectsRepository
from blizzard.runner.leases.asks import IReadAskRepository, IWriteAskRepository
from blizzard.runner.leases.elicitation import IReadElicitationRepository, IWriteElicitationRepository
from blizzard.runner.leases.escalations import IReadEscalationRepository, IWriteEscalationRepository
from blizzard.runner.leases.execution_observation import (
    IReadExecutionObservationRepository,
    IWriteExecutionObservationRepository,
)
from blizzard.runner.leases.git_commit_declaration import IReadGitCommitDeclarationRepository
from blizzard.runner.leases.lease_lock import IWriteLeaseLock
from blizzard.runner.leases.liveness import IReadLeaseLivenessRepository, IWriteLeaseLivenessRepository
from blizzard.runner.leases.operator_requests import (
    IReadAttachmentRepository,
    IReadRequeueRepository,
    IWriteAttachmentRepository,
    IWriteRequeueRepository,
)
from blizzard.runner.leases.overload import IReadOverloadRepository, IWriteOverloadRepository
from blizzard.runner.leases.record import IReadChunkLeaseRepository, IWriteLeaseRecordRepository
from blizzard.runner.leases.resume_intent import IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository
from blizzard.runner.leases.session import IReadLeaseSessionRepository, IWriteLeaseSessionRepository
from blizzard.runner.lifecycle.judgement.checks import IReadCheckRepository, IWriteCheckRepository
from blizzard.runner.lifecycle.judgement.git_commit_declaration import IWriteGitCommitDeclarationRepository
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository, IWriteTakeoverRepository
from blizzard.runner.settings.ports import IReadRunnerSettings, IWriteRunnerSettings
from blizzard.runner.store.runner_bound import RunnerBoundConnections
from blizzard.runner.stores import RunnerStores
from blizzard.runner.throttle.pause import IReadPauseRepository, IWritePauseRepository
from blizzard.runner.throttle.usage_limits import IReadRunnerUsageLimitRepository, IWriteRunnerUsageLimitRepository
from blizzard.runner.tracing.repository import IReadLeaseTraces, IWriteLeaseTraces
from blizzard.runner.transcripts.invocation_boundaries import (
    IReadInvocationBoundaryRepository,
    IWriteInvocationBoundaryRepository,
)
from blizzard.runner.transcripts.ledger import IReadTranscriptLedgerRepository, IWriteTranscriptLedgerRepository
from blizzard.runner.usage.repository import (
    IReadUsageRepository,
    IWriteExternalUsageAttemptRepository,
    IWriteUsageRepository,
)
from tests.support.host_files import host_config_of
from tests.support.runner_fakes import migrated_store_at

#: Each ``RunnerStores`` field's ports: every one a child must resolve to the field's own object.
_PORTS: dict[str, tuple[type[Any], ...]] = {
    "lease_record": (IReadChunkLeaseRepository, IWriteLeaseRecordRepository),
    "session": (IReadLeaseSessionRepository, IWriteLeaseSessionRepository),
    "liveness": (IReadLeaseLivenessRepository, IWriteLeaseLivenessRepository),
    "resume_intent": (IReadLeaseResumeIntentRepository, IWriteLeaseResumeIntentRepository),
    "environments": (IReadEnvironmentRepository, IWriteEnvironmentRepository),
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
    "lease_lock": (IWriteLeaseLock,),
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
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url, hub_url="http://127.0.0.1:9")
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    host_config = host_config_of(config)
    host = build_host_process(host_config)
    try:
        root = HostRoot[Any, Any].serving(host, host_config)
        try:
            yield root.runners.open_composed(BuiltRunner("rn_000a", config))
        finally:
            root.close()
    finally:
        host.close()


def test_every_bundle_field_has_its_ports_listed() -> None:
    assert set(_PORTS) == {each.name for each in fields(RunnerStores)}


def test_every_runner_port_is_the_bundles_own_object(_child: tuple[RunnerProcess, OwnedChild]) -> None:
    runner, child = _child
    stores = child.resolver.get(RunnerStores)
    assert runner.stores is stores
    strays = [
        f"{port.__name__} is not stores.{name}"
        for name, ports in _PORTS.items()
        for port in ports
        if child.resolver.get(port) is not getattr(stores, name)
    ]
    assert strays == []


def test_the_runner_holds_the_childs_connections_and_usage_attempts(
    _child: tuple[RunnerProcess, OwnedChild],
) -> None:
    runner, child = _child
    assert runner.connections is child.resolver.get(RunnerBoundConnections)
    assert runner.external_usage_attempts is child.resolver.get(IWriteExternalUsageAttemptRepository)
