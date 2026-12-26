"""Test doubles for the runner loop's seams — injected at the boundaries only.

The reconciliation steps are a pure function of ``(store, clock, seam clients)``
(``bzh:steppable-loop``), so the unit tier drives them against a real store with these
fakes standing in for the hub, provider, harness, probe, and worktree git.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import weakref
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import structlog
from sqlalchemy import Engine, MetaData, make_url

from tests.support import engine_lifecycle
from tests.support.child_launch import CHECKS
from tests.support.loop_roots import loop_context_of
from tests.support.marks import mark_reports
from tests.support.runner_process import StandaloneRunner, build_runner_process
from tests.support.runner_units import pause_service_over, record_served_answer, transactions_over
from winter_fleet.cli.config_inputs import packaged_flag_registry
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock, IClock, ManualMonotonicClock, SystemClock
from winter_fleet.foundation.credential_renewal import RenewalResult
from winter_fleet.foundation.flags import resolve_flags
from winter_fleet.foundation.invariants import Violation
from winter_fleet.foundation.marks import Icon
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.runner_tokens import RunnerTokenRefusalReason
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.environments import checks
from winter_fleet.runner.environments.provider import (
    AcquiredEnvironment,
    EnvironmentPreparationError,
    IWorkspaceProvider,
    RepoBinding,
    WorkspaceAcquisitionError,
    WorktreeTarget,
)
from winter_fleet.runner.environments.workspaces import IWorkspaces, WorkspaceEntry, WorkspaceRegistry
from winter_fleet.runner.environments.worktree import IWorktreeGit
from winter_fleet.runner.events.broker import EventBroker, RunnerEventPublisher
from winter_fleet.runner.harness.adapter import (
    IHarnessAdapter,
    PendingWorkerHandle,
    ResumeHandle,
    WorkerHandle,
    WorkerIdentityError,
    WorkerPreamble,
)
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability, HarnessVersionCache
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.harness.health import HarnessHealthResult
from winter_fleet.runner.harness.health_cache import HarnessHealthCache
from winter_fleet.runner.harness.observation import ExecutionObservation, ExecutionObservationRequest
from winter_fleet.runner.harness.overload import ProviderOverload
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.session_settings import SessionEnvironment, SessionSettings
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource, TranscriptBatch, TranscriptPosition
from winter_fleet.runner.harness.usage import UsageLimit, UsageSample
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.hub.check_plan import Plan, PlanRequest
from winter_fleet.runner.hub.chunk_status_cache import IChunkViews, ReadThroughChunkViews
from winter_fleet.runner.hub.client import (
    BindingDeclaration,
    ChunkEndedError,
    ChunkNotFoundError,
    ClaimedRoute,
    ClaimRequest,
    DecliningDeclaration,
    FactPushAck,
    HubClientError,
    HubQuestion,
    HubVersionWindow,
    IHubClient,
    PushedFact,
    QueueEntry,
    RegistrationReply,
    RouteClaimOutcome,
    RunnerVersionRefused,
    SubscriptionDeclaration,
    TokenIdentity,
    TokenRefusal,
    TranscriptPush,
    TranscriptPushAck,
    UnenforceableGate,
    VersionRefusal,
)
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.hub.identity import IdentityVerdictHolder, RunnerIdentity, RunnerIdentityHolder
from winter_fleet.runner.hub.mark_reports import MarkReports
from winter_fleet.runner.hub.served_projects import ServedProject
from winter_fleet.runner.hub.verified import VerifiedHubClient
from winter_fleet.runner.leases.internal.worker_stdout_files import WorkerStdoutFiles
from winter_fleet.runner.leases.operator_requests import IReadAttachmentRepository
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease
from winter_fleet.runner.lifecycle.judgement.check_runner import CheckOutcome, ICheckRunner
from winter_fleet.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from winter_fleet.runner.lifecycle.routing import RoutedBinding
from winter_fleet.runner.lifecycle.session import HarnessSelector, SessionResolver
from winter_fleet.runner.lifecycle.shell_runs import ShellRuns
from winter_fleet.runner.loop.context import LoopConfig, LoopContext, ResolvedSubscription, lease_transcript_source
from winter_fleet.runner.loop_wiring import UsageRegistryLookup
from winter_fleet.runner.marks.model import DeclaredMark
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope, EnvelopeNode, GraphArtifact, ProducesSpec, RotateBounds
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion, GateSubmission
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.runner.runtime import migration_runner
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.internal.ask_store import AskStore
from winter_fleet.runner.store.internal.attachment_store import AttachmentStore
from winter_fleet.runner.store.internal.binding_recovery_store import BindingRecoveryStore
from winter_fleet.runner.store.internal.check_store import CheckStore
from winter_fleet.runner.store.internal.elicitation_store import ElicitationStore
from winter_fleet.runner.store.internal.environment_store import EnvironmentStore
from winter_fleet.runner.store.internal.escalation_store import EscalationStore
from winter_fleet.runner.store.internal.execution_observation_store import ExecutionObservationStore
from winter_fleet.runner.store.internal.git_commit_declaration_store import GitCommitDeclarationStore
from winter_fleet.runner.store.internal.host_daemon_liveness_store import DaemonLivenessStore
from winter_fleet.runner.store.internal.host_external_usage_store import ExternalUsageStore
from winter_fleet.runner.store.internal.host_graph_artifact_store import GraphArtifactStore
from winter_fleet.runner.store.internal.host_hosted_runner_store import HostHostedRunnerStore
from winter_fleet.runner.store.internal.host_hub_token_store import HostHubTokenStore
from winter_fleet.runner.store.internal.host_identity_store import HostIdentityStore
from winter_fleet.runner.store.internal.host_ingest_store import HostIngestStore
from winter_fleet.runner.store.internal.host_jti_cache_store import JtiCacheRepository
from winter_fleet.runner.store.internal.host_lane_store import HostLaneStore
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.internal.host_pass_snapshot_store import HostPassSnapshotStore
from winter_fleet.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from winter_fleet.runner.store.internal.host_runner_audit import RunnerAudit
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.host_sign_in_checks_store import SignInChecksStore
from winter_fleet.runner.store.internal.host_usage_limit_store import SubscriptionUsageLimitStore
from winter_fleet.runner.store.internal.host_workspace_prompt_store import WorkspacePromptStore
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.invocation_boundary_store import InvocationBoundaryStore
from winter_fleet.runner.store.internal.lease_liveness_store import LeaseLivenessStore
from winter_fleet.runner.store.internal.lease_record_store import LeaseRecordStore
from winter_fleet.runner.store.internal.lease_resume_intent_store import LeaseResumeIntentStore
from winter_fleet.runner.store.internal.lease_session_store import LeaseSessionStore
from winter_fleet.runner.store.internal.lease_trace_facts_store import LeaseTraceFactsStore
from winter_fleet.runner.store.internal.outbound_store import OutboundStore
from winter_fleet.runner.store.internal.overload_store import OverloadStore
from winter_fleet.runner.store.internal.pause_store import PauseStore
from winter_fleet.runner.store.internal.projects_answer_store import ServedProjectsStore
from winter_fleet.runner.store.internal.requeue_store import RequeueStore
from winter_fleet.runner.store.internal.selftest_result_store import SelfTestResultStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore
from winter_fleet.runner.store.internal.takeover_store import TakeoverStore
from winter_fleet.runner.store.internal.token_store import TokenStore
from winter_fleet.runner.store.internal.transactions import RunnerBoundTransactions
from winter_fleet.runner.store.internal.transcript_ledger_store import TranscriptLedgerStore
from winter_fleet.runner.store.internal.usage_limit_store import RunnerUsageLimitStore
from winter_fleet.runner.store.internal.usage_store import UsageStore
from winter_fleet.runner.store.schema import metadata as runner_metadata
from winter_fleet.runner.store.schema import transcript_outbound_buffer, transcript_segments
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.stores import (
    HostStores,
    IReadRunnerStore,
    IWriteRunnerStore,
    RunnerStores,
)
from winter_fleet.runner.subscriptions.credential_renewer import ICredentialRenewer, RenewalOutcome
from winter_fleet.runner.subscriptions.subscription_sampler import (
    ExternalSubscriptionUsageSnapshot,
    ISubscriptionSampler,
    SampleMiss,
)
from winter_fleet.runner.throttle.usage_limits import UsageLimitMark
from winter_fleet.runner.transactions import RunnerReadTransaction, RunnerTransaction
from winter_fleet.runner.transcripts.archived_repository import ArchivedTranscript
from winter_fleet.runner.transcripts.repository import IReadTranscriptRepository
from winter_fleet.runner.usage.recorder import UsageRecorder
from winter_fleet.runner.usage.repository import IWriteUsageRepository, derive_invocation_cost
from winter_fleet.tools.invariants import runner_invariants
from winter_fleet.wire.transcript_segment import TranscriptSegmentRecord

#: The runner every test store is bound to unless a test names another — the id :class:`FakeHub` mints by default, so
#: a fixture's registration adopts the binding it already holds.
FIXTURE_RUNNER_ID = "r1"

#: Tracing off: the settings a runner resolves from an environ that enables none.
NO_TRACING = TracingSettings.of({})


class SqlAlchemyRunnerStore(
    LeaseRecordStore,
    LeaseSessionStore,
    LeaseLivenessStore,
    LeaseResumeIntentStore,
    EnvironmentStore,
    BindingRecoveryStore,
    TranscriptLedgerStore,
    TokenStore,
    WorkspacePromptStore,
    OutboundStore,
    OverloadStore,
    AskStore,
    PauseStore,
    RunnerIdentityStore,
    ServedProjectsStore,
    TakeoverStore,
    RequeueStore,
    EscalationStore,
    UsageStore,
    ExternalUsageStore,
    HostLaneStore,
    HostIdentityStore,
    DaemonLivenessStore,
    AttachmentStore,
    GitCommitDeclarationStore,
    CheckStore,
    GraphArtifactStore,
    ElicitationStore,
    InvocationBoundaryStore,
    SelfTestResultStore,
    LeaseTraceFactsStore,
    RunnerUsageLimitStore,
    ExecutionObservationStore,
):
    """The flat, every-concept-at-once runner store — test support only:
    production composes the extracted concept adapters individually via
    :func:`~winter_fleet.runner.store.wiring.runner_store_bundle`, never this class. Kept here because a
    test fixture wants one object standing in for every concept at once, structurally
    satisfying every one of the nineteen concept Protocols by inheritance.

    ``engine`` is public on purpose: tests seed and inspect rows, build sibling stores, and
    instrument tracing over the same engine the store runs on — exposing it is the fixture's point."""

    def __init__(
        self, engine: Engine, errors: RunnerStoreErrorFactory, runner_id: str | None = FIXTURE_RUNNER_ID
    ) -> None:
        store = RunnerStoreConnections(engine, errors, runner_id)
        self.connections = store
        LeaseRecordStore.__init__(self, store)
        LeaseSessionStore.__init__(self, store)
        LeaseLivenessStore.__init__(self, store)
        LeaseResumeIntentStore.__init__(self, store)
        EnvironmentStore.__init__(self, store)
        BindingRecoveryStore.__init__(self, store)
        TranscriptLedgerStore.__init__(self, store)
        TokenStore.__init__(self, store)
        WorkspacePromptStore.__init__(self, store)
        OutboundStore.__init__(self, store)
        OverloadStore.__init__(self, store)
        AskStore.__init__(self, store)
        PauseStore.__init__(self, store)
        RunnerIdentityStore.__init__(self, store)
        ServedProjectsStore.__init__(self, store)
        TakeoverStore.__init__(self, store)
        RequeueStore.__init__(self, store)
        EscalationStore.__init__(self, store)
        UsageStore.__init__(self, store)
        ExternalUsageStore.__init__(self, store)
        HostLaneStore.__init__(self, store)
        HostIdentityStore.__init__(self, store)
        DaemonLivenessStore.__init__(self, store)
        AttachmentStore.__init__(self, store)
        GitCommitDeclarationStore.__init__(self, store)
        CheckStore.__init__(self, store)
        GraphArtifactStore.__init__(self, store)
        ElicitationStore.__init__(self, store)
        InvocationBoundaryStore.__init__(self, store)
        SelfTestResultStore.__init__(self, store)
        LeaseTraceFactsStore.__init__(self, store)
        RunnerUsageLimitStore.__init__(self, store)
        self._engine = engine
        self._errors = errors

    @property
    def engine(self) -> Engine:
        """The engine every concept store here writes through."""
        return self._engine

    def begin(self) -> AbstractContextManager[RunnerTransaction]:
        """One write unit of this store's runner opener."""
        return RunnerBoundTransactions(self.connections, HostLockStore()).begin()

    def read(self) -> AbstractContextManager[RunnerReadTransaction]:
        """One read-only unit over this store's database."""
        return RunnerBoundTransactions(self.connections, HostLockStore()).read()


def runner_store_errors() -> RunnerStoreErrorFactory:
    """The runner-store seam every test's ``SqlAlchemyRunnerStore``
    construction supplies — one helper so its call sites construct it identically."""
    return RunnerStoreErrorFactory(structlog.get_logger("test"))


def daemon_store(engine: Engine) -> SqlAlchemyRunnerStore:
    """A store over a running daemon's own file, bound to the runner its identity row there names — the one ``init``
    joined or its first registration recorded, not the fixture runner, which the hub that daemon registered with never
    minted. Unbound while the file names none yet: reads answer empty, and a write refuses."""
    named = RunnerAudit(RunnerStoreConnections(engine, runner_store_errors())).named_runners()
    return SqlAlchemyRunnerStore(engine, runner_store_errors(), named[-1] if named else None)


def registered_fixture_store(engine: Engine, runner_id: str = FIXTURE_RUNNER_ID) -> SqlAlchemyRunnerStore:
    """A store bound to the fixture runner (or ``runner_id``), with that runner's identity row recorded — so an API served over the same
    file, never registered by a tick of its own, adopts the fixture runner and reads what this store seeds."""
    store = SqlAlchemyRunnerStore(engine, runner_store_errors(), runner_id)
    store.record_runner_identity(RunnerIdentity(runner_id, "runner-local", REGISTERED_AT))
    return store


def record_usage(
    usage: IWriteUsageRepository,
    *,
    lease_id: str,
    chunk_id: str,
    node_id: str,
    epoch: int,
    generation: int,
    sample: UsageSample,
    recorded_at: datetime,
) -> int | None:
    """``record_usage`` as ``UsageRecorder`` drives it: the session's banked basis, then the
    domain cost policy, then the store's verbatim write."""
    cost = derive_invocation_cost(sample, usage.session_cost_basis(lease_id))
    return usage.record_usage(
        lease_id=lease_id,
        chunk_id=chunk_id,
        node_id=node_id,
        epoch=epoch,
        generation=generation,
        sample=sample,
        cost=cost,
        recorded_at=recorded_at,
    )


def make_store(tmp_path_url: str, runner_id: str | None = FIXTURE_RUNNER_ID) -> SqlAlchemyRunnerStore:
    """A migrated (schema-created) runner store over a fresh sqlite file, bound to ``runner_id``."""
    engine = create_engine_from_url(tmp_path_url)
    create_all(runner_metadata, engine)
    return SqlAlchemyRunnerStore(engine, runner_store_errors(), runner_id)


_runner_prototype_lock = threading.Lock()
_runner_prototype_tmp: tempfile.TemporaryDirectory[str] | None = None
_runner_prototype_db: Path | None = None


def runner_migration_prototype() -> Path:
    """A runner store migrated to head exactly once per process — a test that needs a
    real, Alembic-migrated file (rather than :func:`make_store`'s create-all shortcut)
    copies this file instead of re-running the runner's ~39 revisions.

    Safe to share regardless of the ``RunnerConfig`` a caller would otherwise build: the
    migration tree branches on nothing but its own code, never on a config field. Lives
    under its own per-process temp dir, cleaned up by :class:`tempfile.TemporaryDirectory`'s
    own finalizer."""
    global _runner_prototype_tmp, _runner_prototype_db
    with _runner_prototype_lock:
        if _runner_prototype_db is None:
            _runner_prototype_tmp = tempfile.TemporaryDirectory(prefix="blizzard-runner-migration-proto-")
            root = Path(_runner_prototype_tmp.name)
            db_url = f"sqlite:///{root / 'runner.db'}"
            with engine_lifecycle.prototype():
                migration_runner(RunnerConfig(root=root, db_url=db_url)).upgrade("head")
                _checkpoint_sqlite(db_url)
            _runner_prototype_db = root / "runner.db"
        return _runner_prototype_db


def migrated_store_at(db_url: str) -> None:
    """Lay a head-migrated runner store at ``db_url``'s sqlite file unless one is already there —
    what ``host`` does before it builds its process graph, which reads the identity row at boot."""
    path = Path(make_url(db_url).database or "")
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(runner_migration_prototype(), path)


def _checkpoint_sqlite(db_url: str) -> None:
    """Flush a sqlite file's WAL back into itself and drop the connection — a bare copy
    of the ``.db`` file is only a complete store once no ``-wal``/``-shm`` sidecar is
    load-bearing."""
    engine = create_engine_from_url(db_url)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        engine.dispose()


def make_host_stores(store: SqlAlchemyRunnerStore, clock: IClock | None = None) -> HostStores:
    """The :class:`HostStores` bundle over one flat store — its host-scoped concepts the same object, the jti cache and
    the two exempt members built over its connections."""
    return HostStores(
        workspace_prompt=store,
        graph_artifacts=store,
        jti_cache=JtiCacheRepository(store.connections, clock or SystemClock()),
        sign_in_checks=SignInChecksStore(store.connections),
        locks=HostLockStore(),
        daemon_liveness=store,
        external_usage=store,
        host_lane=store,
        host_identity=store,
        host_ingests=HostIngestStore(store.connections),
        hub_tokens=HostHubTokenStore(store.connections),
        hosted_runners=HostHostedRunnerStore(store.connections),
        usage_limits=SubscriptionUsageLimitStore(store.connections),
        settings=HostSettingsStore(store.connections, clock or SystemClock()),
        workspaces=HostWorkspaceStore(store.connections, clock or SystemClock()),
        subscriptions=HostSubscriptionStore(store.connections, clock or SystemClock()),
        pass_snapshot=HostPassSnapshotStore(store.connections, clock or SystemClock()),
        runner_audit=RunnerAudit(store.connections),
    )


@contextmanager
def opened_host_stores(db_url: str) -> Generator[HostStores]:
    """The host stores over the store at ``db_url``, on an engine of their own that is disposed on exit."""
    engine = create_engine_from_url(db_url)
    try:
        yield make_host_stores(SqlAlchemyRunnerStore(engine, runner_store_errors()))
    finally:
        engine.dispose()


def make_stores(store: SqlAlchemyRunnerStore) -> RunnerStores:
    """The :class:`RunnerStores` bundle over one flat store — every field the same object,
    since :class:`SqlAlchemyRunnerStore` structurally satisfies every concept Protocol."""
    return RunnerStores(
        lease_record=store,
        session=store,
        liveness=store,
        resume_intent=store,
        environments=store,
        binding_recovery=store,
        transcript_ledger=store,
        tokens=store,
        outbound=store,
        overload=store,
        asks=store,
        pause=store,
        identity=store,
        settings=RunnerSettingsStore(store.connections, SystemClock()),
        served_projects=store,
        takeover=store,
        requeue=store,
        escalations=store,
        usage=store,
        attachments=store,
        git_commit_declarations=store,
        transactions=transactions_over(store),
        checks=store,
        elicitations=store,
        invocation_boundaries=store,
        selftest_results=store,
        lease_traces=store,
        usage_limits=store,
        execution_observations=store,
    )


def create_all(md: MetaData, engine: Engine) -> None:
    md.create_all(engine)


def strip_transcript_segments(store: object) -> None:
    """Erase the segment ledger and its lane buffer — the pre-lane store shape the
    backfill exists for. Unreachable through the write API, whose only
    session-id writer stamps a segment in the same transaction.

    ``store`` is typed loosely: any one field of a :func:`make_stores` bundle is, at
    runtime, the same flat :class:`SqlAlchemyRunnerStore` this asserts for."""
    assert isinstance(store, SqlAlchemyRunnerStore)
    with store.engine.begin() as conn:
        conn.execute(store.connections.delete(transcript_outbound_buffer))
        conn.execute(store.connections.delete(transcript_segments))


class StubbedBufferBytesStore:
    """A real store reading a scripted ``outstanding_transcript_buffer_bytes`` — the pump's
    backpressure cap, crossed without materializing hundreds of MB of real payload. Values
    are consumed one per call and the last repeats, so a test can let one read pass the cap
    and a later one trip it. ``calls`` counts every read, for asserting ``run()``'s own
    once-per-run hoist queries this exactly once regardless of segment count."""

    def __init__(self, inner: object, *outstanding_bytes: int) -> None:
        self._inner = inner
        self._values = list(outstanding_bytes)
        self.calls = 0

    def outstanding_transcript_buffer_bytes(self) -> int:
        self.calls += 1
        return self._values.pop(0) if len(self._values) > 1 else self._values[0]

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


class CountingAttachmentStore:
    """A real store, wrapped to count ``attachments_for_lease`` (full content) and
    ``attachment_names_for_lease`` (names only, hoist) calls separately — lets a
    test assert the produces-coverage check reads only names while `_judged`'s asset
    harvest still reads full content, on the very same lease."""

    def __init__(self, inner: IReadAttachmentRepository) -> None:
        self._inner = inner
        self.attachments_for_lease_calls: list[str] = []
        self.attachment_names_for_lease_calls: list[str] = []

    def attachments_for_lease(
        self, lease_id: str, *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, str]:
        self.attachments_for_lease_calls.append(lease_id)
        return self._inner.attachments_for_lease(lease_id, transaction=transaction)

    def attachment_names_for_lease(self, lease_id: str) -> set[str]:
        self.attachment_names_for_lease_calls.append(lease_id)
        return self._inner.attachment_names_for_lease(lease_id)

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


def runner_invariant_violations(store: object) -> list[Violation]:
    """The runner store's durable invariants, asserted over this store's own engine — the
    checker the crash sweep runs, reachable from a component test."""
    assert isinstance(store, SqlAlchemyRunnerStore)
    return runner_invariants(store.engine).run()


@dataclass(frozen=True)
class PeekCall:
    """One ``peek_queue`` call the fake recorded: the capabilities, the policy and the project it was sent."""

    capabilities: list[HarnessCapability]
    policy: QueueMatchPolicy
    project: str | None = None
    projects: list[str] | None = None
    repository_targets: bool = False
    shell_checks: bool = False
    shell_only: bool = False


#: The bearer token a :class:`FakeHub` client presents unless a test hands it another.
FAKE_RUNNER_TOKEN = "test-runner-token"

#: When a seeded identity's registration succeeded — fixed, so seeding never reads a test's clock.
REGISTERED_AT = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)


def matched_verdict() -> IdentityVerdictHolder:
    """A verdict already matched — the state a hosted runner's check reaches against its own hub."""
    return IdentityVerdictHolder("winter-fleet runner store reset /runner", state=IdentityState.MATCHED)


def usage_limit_mark(
    marked_at: datetime,
    *,
    resets_in: timedelta | None = timedelta(hours=1),
    window: str | None = None,
    generation: int = 1,
) -> UsageLimitMark:
    """A worker's usage-limit mark at ``marked_at``, naming a reset ``resets_in`` later (none when ``None``) and, with
    ``window``, holding that window under the same reset."""
    resets_at = marked_at + resets_in if resets_in is not None else None
    return UsageLimitMark(
        marked_at=marked_at,
        resets_at=resets_at,
        window=window,
        window_resets_at=resets_at if window is not None else None,
        harness_id=CLAUDE_CODE_HARNESS_ID,
        detail="usage limit reached",
        lease_id="lease_limited",
        epoch=1,
        generation=generation,
        invocation_kind="worker",
    )


def fixed_hub_token(token: str = FAKE_RUNNER_TOKEN) -> HubTokenHolder:
    """A held token with no stored row behind it — never replaced, as a test's context needs."""
    return HubTokenHolder(token)


def registered_identity(runner_id: str = "r1", runner_name: str = "runner-local") -> RunnerIdentityHolder:
    """A holder answering one successful registration — the identity a status, control or federation
    surface reads for a runner that has registered."""
    return RunnerIdentityHolder(
        RunnerIdentity(runner_id=runner_id, runner_name=runner_name, registered_at=REGISTERED_AT)
    )


@dataclass(frozen=True)
class ReleaseCall:
    """One :meth:`FakeHub.release` call, as the runner sent it."""

    chunk_id: str
    epoch: int
    route_token: str | None
    reason: str


class FakeArtifactChecker:
    """A scriptable :class:`IArtifactChecker`: passes, refuses with ``refusal``, or raises ``HubClientError``
    while ``down``; records every call as ``(chunk_id, name, content)``."""

    def __init__(self, *, refusal: str | None = None, down: bool = False) -> None:
        self.refusal = refusal
        self.down = down
        self.calls: list[tuple[str, str, str]] = []

    def check_artifact(self, chunk_id: str, name: str, content: str) -> str | None:
        self.calls.append((chunk_id, name, content))
        if self.down:
            raise HubClientError("fake hub is down")
        return self.refusal


class FakeHub:
    """A scriptable :class:`IHubClient`: canned queue/claim/apply/envelope/chunk.

    ``down`` raises :class:`HubClientError`; ``not_found`` 404s `get_envelope`
    and omits the id from a `chunk_statuses` response.
    """

    def __init__(self, *, default_runner_id: str = FIXTURE_RUNNER_ID) -> None:
        # The runner id this client's token was issued to — what a registration replies, and what the
        # unscripted `chunk_statuses` fallback's route reports as holding the chunk.
        self.default_runner_id = default_runner_id
        self.check_plans: dict[str, Plan] = {}
        self.check_plan_calls: list[tuple[str, PlanRequest]] = []
        # The bearer token this client presents, and the tokens the hub holds, each to the runner id it
        # was issued to: a fleet call resolves its caller from the presented token, refusing an unheld one with 401.
        self.scripted_token = FAKE_RUNNER_TOKEN
        self._held: HubTokenHolder | None = None
        self.issued: dict[str, str] = {FAKE_RUNNER_TOKEN: default_runner_id}
        # The tenant registration and the identity read answer with; ``None`` plays a hub that predates tenants.
        self.tenant_id: str | None = None
        self.tenant_name: str | None = None
        #: The ``fleet`` flags the identity answer carries.
        self.fleet_flags: dict[str, bool] = {}
        # The served projects every registration answers with; `None` is a hub that predates projects.
        self.served_projects: tuple[ServedProject, ...] | None = None
        self.hub_version: str | None = None
        self.window: HubVersionWindow | None = None
        self.unenforceable_gates: tuple[UnenforceableGate, ...] | None = None
        #: The digest a registration's reply asks for, and whether its upload is refused.
        self.mark_icon_wanted: str | None = None
        self.icon_upload_refused = False
        # Raised by every registration while set; the call is still recorded.
        self.version_refusal: VersionRefusal | None = None
        self.queue: list[QueueEntry] = []
        # A per-call scripted sequence: when set, each `peek_queue`
        # call pops its own response instead of reading the static `queue` above.
        self.queue_responses: list[list[QueueEntry]] = []
        self.peek_queue_calls = 0  # counts `peek_queue` calls — one per Fill.run()
        # One entry per `peek_queue` call, naming the request it carried —
        # lets a test assert on the capabilities/policy the call site sends.
        self.peek_queue_requests: list[PeekCall] = []
        # Whether a peek naming a project is narrowed to it, as a current hub does; ``False`` plays a hub too old
        # to honor ``project``, answering every served project's head.
        self.narrows_peek = True
        self.claim_outcome: RouteClaimOutcome | None = None
        self.apply_responses: list[ApplyReply] = []
        self.envelopes: dict[str, Envelope] = {}
        self.chunks: dict[str, ChunkState] = {}
        self.binding_store: SqlAlchemyRunnerStore | None = None
        # One entry per `chunk_statuses` call, naming the ids it requested —
        # lets a test assert on the per-tick batching the cache is built for.
        self.chunk_statuses_calls: list[list[str]] = []
        self.claims: list[ClaimRequest] = []
        self.completions: list[tuple[str, Completion]] = []
        self.decisions_submitted: list[tuple[str, GateSubmission]] = []
        self.decision_responses: list[ApplyReply] = []
        self.pushed: list[PushedFact] = []
        self.high_water: dict[str, int] = {}
        # One entry per `push_facts` call, naming the seqs it carried — lets a test assert
        # on batching, distinct from `pushed`'s own flattened what-eventually-landed log.
        self.push_facts_calls: list[list[int]] = []
        # The transcript lane's own push log and mark — structurally separate from the
        # fact lane's above.
        self.transcripts_pushed: list[TranscriptSegmentRecord] = []
        self.transcript_high_water: dict[str, int] = {}
        # One entry per `push_transcripts` call, naming the seqs it carried.
        self.push_transcripts_calls: list[list[int]] = []
        # Seqs to cap-reject-but-ack, scripted, so a test can surface a cap rejection.
        self.reject_transcript_seqs: set[int] = set()
        self.refuse_transcript_seqs: set[int] = set()  # acked, never stored: another owner's (chunk, epoch)
        self.questions: dict[str, HubQuestion] = {}
        self.delivered: list[tuple[str, HubQuestion]] = []
        self.registered: list[tuple[str, str]] = []  # (declared name, workspace_id)
        self.registered_capacities: list[int | None] = []  # env_capacity per register call
        self.registered_urls: list[str | None] = []  # url per register call
        self.registered_redirect_uris: list[tuple[str, ...]] = []  # redirect_uris per register call
        # capabilities per register call
        self.registered_capabilities: list[tuple[HarnessCapability, ...]] = []
        self.registered_shell_checks: list[bool] = []
        # subscriptions per register call
        self.registered_subscriptions: list[tuple[SubscriptionDeclaration, ...] | None] = []
        self.registered_gates: list[tuple[str, ...]] = []
        self.registered_projects: list[tuple[str, ...] | None] = []
        self.registered_bindings: list[tuple[BindingDeclaration, ...] | None] = []
        self.registered_agents: list[int | None] = []
        self.registered_subscription: list[str | None] = []
        self.registered_declining: list[tuple[DecliningDeclaration, ...] | None] = []
        self.registered_marks: list[DeclaredMark | None] = []
        self.uploaded_icons: list[tuple[str, Icon]] = []
        self.paused = False  # the hub-side pause brake this fake reports back
        self.down = False
        # chunk ids `get_envelope` 404s for; `chunk_statuses` never raises for
        # one of these — it simply omits it from the returned mapping.
        self.not_found: set[str] = set()
        # chunk ids `get_envelope` and `rekey_route_token` refuse 409 as ended.
        self.ended: set[str] = set()
        self.get_envelope_calls: list[str] = []  # chunk ids `get_envelope` was called for
        self.hub_advance_calls: list[str] = []  # chunk ids `hub_advance` was called for (#66)
        self.rekey_calls: list[str] = []  # chunk ids `rekey_route_token` was called for
        self.get_question_calls: list[str] = []  # question ids `get_question` was called for
        self.rekey_responses: dict[str, str] = {}  # chunk_id -> the plaintext to hand back
        self.releases: list[ReleaseCall] = []  # one per `release` call the fake reached
        self.release_refused: set[str] = set()  # chunk ids `release` refuses, as a 409, 403, or 404 would

    @property
    def token(self) -> str:
        """The bearer token this client presents: the runner's held token once :meth:`presents` binds
        one, as a client authorizing each request from it does, else the scripted one."""
        if self._held is not None:
            bearer = self._held.auth_headers().get("Authorization", "")
            return bearer.removeprefix("Bearer ")
        return self.scripted_token

    @token.setter
    def token(self, value: str) -> None:
        self.scripted_token = value

    def presents(self, held: HubTokenHolder) -> None:
        """Present ``held``'s current token on every call from now on."""
        self._held = held

    def peek_queue(
        self,
        capabilities: Sequence[HarnessCapability],
        *,
        policy: QueueMatchPolicy,
        project: str | None = None,
        projects: Sequence[str] | None = None,
        repository_targets: bool = False,
        shell_checks: bool = False,
        shell_only: bool = False,
    ) -> list[QueueEntry]:
        self.peek_queue_calls += 1
        self.peek_queue_requests.append(
            PeekCall(
                capabilities=list(capabilities),
                policy=policy,
                project=project,
                projects=None if projects is None else list(projects),
                repository_targets=repository_targets,
                shell_checks=shell_checks,
                shell_only=shell_only,
            )
        )
        entries = self.queue_responses.pop(0) if self.queue_responses else list(self.queue)
        if shell_only and self.narrows_peek:
            entries = [entry for entry in entries if entry.shell_node]
        if projects is not None and self.narrows_peek:
            if len(projects) == 1:
                project = projects[0]  # a scripted entry naming no project is taken as the lone named one's own
                return [
                    replace(entry, project_id=project) if entry.project_id is None else entry
                    for entry in entries
                    if entry.project_id in (None, project)
                ]
            return [entry for entry in entries if entry.project_id in projects]
        if project is None or not self.narrows_peek:
            return entries
        # A scripted entry naming no project is taken as the peeked project's own.
        return [
            replace(entry, project_id=project) if entry.project_id is None else entry
            for entry in entries
            if entry.project_id in (None, project)
        ]

    def _caller(self) -> str:
        """The runner id the presented token resolves to — a 401 for a token the hub does not hold."""
        runner_id = self.issued.get(self.token)
        if runner_id is None:
            raise HubClientError("401 unknown runner token")
        return runner_id

    def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
        self._caller()
        self.claims.append(claim)
        assert self.claim_outcome is not None, "no claim outcome scripted"
        return self.claim_outcome

    def submit_completion(self, chunk_id: str, completion: Completion) -> ApplyReply:
        if self.down:
            raise HubClientError("fake hub is down")
        self.completions.append((chunk_id, completion))
        assert self.apply_responses, "no apply response scripted"
        return self.apply_responses.pop(0)

    def submit_decision(self, chunk_id: str, gate: GateSubmission) -> ApplyReply:
        if self.down:
            raise HubClientError("fake hub is down")
        self.decisions_submitted.append((chunk_id, gate))
        if self.decision_responses:
            return self.decision_responses.pop(0)
        return ApplyReply(outcome=ApplyOutcome.PARKED_AT_GATE, detail="parked at gate")

    def push_facts(self, facts: Sequence[PushedFact]) -> FactPushAck:
        if self.down:
            raise HubClientError("fake hub is down")
        runner_id = self._caller()
        self.push_facts_calls.append([fact.seq for fact in facts])
        mark = self.high_water.get(runner_id, 0)
        applied: list[int] = []
        already: list[int] = []
        for fact in sorted(facts, key=lambda f: f.seq):
            if fact.seq <= mark:
                already.append(fact.seq)
                continue
            self.pushed.append(fact)
            mark = fact.seq
            applied.append(fact.seq)
        self.high_water[runner_id] = mark
        return FactPushAck(high_water=mark, applied=applied, already_applied=already, rejected=[], route_ended=[])

    def push_transcripts(self, records: Sequence[TranscriptPush]) -> TranscriptPushAck:
        if self.down:
            raise HubClientError("fake hub is down")
        runner_id = self._caller()
        # Validated into the wire record exactly as the httpx2 binding does, so a test reads what shipped.
        shipped = [TranscriptSegmentRecord.model_validate({"seq": r.seq, **r.body}) for r in records]
        self.push_transcripts_calls.append([record.seq for record in shipped])
        mark = self.transcript_high_water.get(runner_id, 0)
        applied: list[int] = []
        already: list[int] = []
        capped: list[int] = []
        refused: list[int] = []
        for record in sorted(shipped, key=lambda r: r.seq):
            if record.seq <= mark:
                # A lost-ack retry of an already-decided seq reports its cap outcome, not
                # bare idempotency (contract owned by the hub's transcript ingest).
                if record.seq in self.reject_transcript_seqs:
                    capped.append(record.seq)
                else:
                    already.append(record.seq)
                continue
            mark = record.seq
            if record.seq in self.refuse_transcript_seqs:
                refused.append(record.seq)
                continue
            if record.seq in self.reject_transcript_seqs:
                # Cap-rejected-but-acked: the mark still advances past it
                # (`TranscriptIngestService._apply` — every reachable outcome advances the mark).
                capped.append(record.seq)
                continue
            self.transcripts_pushed.append(record)
            applied.append(record.seq)
        self.transcript_high_water[runner_id] = mark
        return TranscriptPushAck(
            high_water=mark,
            applied=applied,
            already_applied=already,
            capped=capped,
            refused=refused,
        )

    def get_envelope(self, chunk_id: str) -> Envelope:
        self.get_envelope_calls.append(chunk_id)
        if chunk_id in self.not_found:
            raise ChunkNotFoundError(f"chunk {chunk_id} unknown")
        if chunk_id in self.ended:
            raise ChunkEndedError(f"chunk {chunk_id} ended", detail="chunk has ended")
        return self.envelopes[chunk_id]

    def chunk_statuses(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        if self.down:
            raise HubClientError("fake hub is down")
        ids = list(chunk_ids)
        self.chunk_statuses_calls.append(ids)
        found: dict[str, ChunkState] = {}
        for chunk_id in ids:
            if chunk_id in self.not_found:
                continue  # omitted, never a 404 (batch-read contract: `IChunkStatusReader.chunk_statuses`)
            if chunk_id in self.chunks:
                found[chunk_id] = self.chunks[chunk_id]
                continue
            # Default a hub-node-held chunk to `delivering` with its route still ours — the
            # common case — unless a test scripts something else (e.g. a released route).
            bindings = self.binding_store.bindings_for_chunk(chunk_id) if self.binding_store is not None else []
            found[chunk_id] = ChunkState(
                chunk_id=chunk_id,
                status=ChunkStatus.DELIVERING,
                route_runner_id=self.default_runner_id,
                route_workspace_id=bindings[0].workspace_id if bindings else None,
                route_environment_ids=[binding.environment_id for binding in bindings] if bindings else None,
                latest_epoch=1,
            )
        return found

    def hub_advance(self, chunk_id: str) -> None:
        if self.down:
            raise HubClientError("fake hub is down")
        self.hub_advance_calls.append(chunk_id)

    def check_artifact(self, chunk_id: str, name: str, content: str) -> str | None:
        if self.down:
            raise HubClientError("fake hub is down")
        return None

    def check_plan(self, chunk_id: str, request: PlanRequest) -> Plan:
        self.check_plan_calls.append((chunk_id, request))
        if self.down:
            raise HubClientError("fake hub is down")
        return self.check_plans[chunk_id]

    def get_question(self, question_id: str) -> HubQuestion:
        self.get_question_calls.append(question_id)
        return self.questions[question_id]

    def register_runner(
        self,
        name: str,
        workspace_id: str,
        *,
        env_capacity: int | None = None,
        url: str | None = None,
        redirect_uris: tuple[str, ...] = (),
        capabilities: tuple[HarnessCapability, ...] = (),
        shell_checks: bool = False,
        subscriptions: tuple[SubscriptionDeclaration, ...] | None = (),
        gates: tuple[str, ...] = (),
        projects: tuple[str, ...] | None = None,
        bindings: tuple[BindingDeclaration, ...] | None = None,
        agents: int | None = None,
        subscription: str | None = None,
        declining: tuple[DecliningDeclaration, ...] | None = None,
        mark: DeclaredMark | None = None,
    ) -> RegistrationReply:
        if self.down:
            raise HubClientError("fake hub is down")
        runner_id = self._caller()
        self.registered.append((name, workspace_id))
        self.registered_capacities.append(env_capacity)
        self.registered_urls.append(url)
        self.registered_redirect_uris.append(redirect_uris)
        self.registered_capabilities.append(capabilities)
        self.registered_shell_checks.append(shell_checks)
        self.registered_subscriptions.append(subscriptions)
        self.registered_gates.append(gates)
        self.registered_projects.append(projects)
        self.registered_bindings.append(bindings)
        self.registered_agents.append(agents)
        self.registered_subscription.append(subscription)
        self.registered_declining.append(declining)
        self.registered_marks.append(mark)
        if self.version_refusal is not None:
            raise RunnerVersionRefused(self.version_refusal)
        return RegistrationReply(
            runner_id=runner_id,
            runner_name=name,
            first_registration=len(self.registered) == 1,
            tenant_id=self.tenant_id,
            tenant_name=self.tenant_name,
            projects=self.served_projects,
            hub_version=self.hub_version,
            window=self.window,
            unenforceable_gates=self.unenforceable_gates,
            mark_icon_wanted=self.mark_icon_wanted,
        )

    def upload_mark_icon(self, runner_id: str, icon: Icon) -> None:
        self.uploaded_icons.append((runner_id, icon))
        if self.down or self.icon_upload_refused:
            raise HubClientError("fake hub refused the icon")

    def identity(self) -> TokenIdentity | TokenRefusal:
        """``GET /api/fleet/identity`` — the runner the presented token was issued to, or unknown."""
        if self.down:
            raise HubClientError("fake hub is down")
        runner_id = self.issued.get(self.token)
        if runner_id is None:
            return TokenRefusal(reason=RunnerTokenRefusalReason.UNKNOWN)
        return TokenIdentity(
            runner_id=runner_id,
            runner_name="runner-local",
            tenant_id=self.tenant_id,
            tenant_name=self.tenant_name,
            fleet_flags=dict(self.fleet_flags),
        )

    def fetch_runner_paused(self, runner_id: str) -> bool:
        if self.down:
            raise HubClientError("fake hub is down")
        if runner_id != self._caller():
            raise HubClientError(f"403 runner {runner_id} is not the caller")
        return self.paused

    def rekey_route_token(self, chunk_id: str) -> str:
        if chunk_id in self.not_found:
            raise ChunkNotFoundError(f"chunk {chunk_id} unknown")
        if chunk_id in self.ended:
            raise ChunkEndedError(f"chunk {chunk_id} ended", detail="chunk has ended")
        if self.down:
            raise HubClientError("fake hub is down")
        self.rekey_calls.append(chunk_id)
        token = self.rekey_responses.get(chunk_id, "rtok_rekeyed")
        return token

    def rekey_route_token_for_recovery(self, chunk_id: str, *, route_id: str) -> str:
        view = self.chunks.get(chunk_id)
        if view is None or view.route_id != route_id:
            raise HubClientError("route changed")
        return self.rekey_route_token(chunk_id)

    def chunk_definitively_missing(self, chunk_id: str) -> bool:
        if self.down:
            raise HubClientError("fake hub is down")
        return chunk_id in self.not_found

    def release(self, chunk_id: str, *, epoch: int, route_token: str | None, reason: str) -> bool:
        if self.down:
            raise HubClientError("fake hub is down")
        self.releases.append(ReleaseCall(chunk_id, epoch, route_token, reason))
        return chunk_id not in self.release_refused

    def release_incomplete_binding(
        self,
        chunk_id: str,
        *,
        epoch: int,
        route_token: str,
        route_id: str,
        workspace_id: str,
        environment_ids: list[str],
        local_environment_ids: list[str],
        local_workspace_ids: list[str | None],
    ) -> bool:
        view = self.chunks.get(chunk_id)
        if (
            view is None
            or view.route_id != route_id
            or view.route_runner_id != self._caller()
            or view.status not in (ChunkStatus.RUNNING, ChunkStatus.NEEDS_HUMAN)
            or view.pause is not None
            or view.decision is not None
            or (view.latest_epoch or 0) != epoch
            or view.route_workspace_id != workspace_id
            or set(view.route_environment_ids or ()) != set(environment_ids)
            or (set(environment_ids) == set(local_environment_ids) and set(local_workspace_ids) == {workspace_id})
        ):
            return False
        if not self.release(chunk_id, epoch=epoch, route_token=route_token, reason="incomplete-binding"):
            return False
        self.chunks[chunk_id] = replace(
            view,
            status=ChunkStatus.NEEDS_HUMAN if view.status == ChunkStatus.NEEDS_HUMAN else ChunkStatus.READY,
            route_id=None,
            route_runner_id=None,
            route_workspace_id=None,
            route_environment_ids=None,
        )
        return True

    def release_active_dormant(
        self, chunk_id: str, *, epoch: int, route_id: str, workspace_id: str, environment_ids: list[str]
    ) -> bool:
        if self.down:
            raise HubClientError("fake hub is down")
        view = self.chunks.get(chunk_id)
        if (
            view is None
            or view.route_id != route_id
            or view.route_runner_id != self._caller()
            or view.status != ChunkStatus.RUNNING
            or view.pause is not None
            or view.decision is not None
            or view.latest_epoch != epoch
            or view.route_workspace_id != workspace_id
            or set(view.route_environment_ids or ()) != set(environment_ids)
            or chunk_id in self.release_refused
        ):
            return False
        self.chunks[chunk_id] = replace(
            view,
            status=ChunkStatus.READY,
            route_id=None,
            route_runner_id=None,
            route_workspace_id=None,
            route_environment_ids=None,
        )
        return True

    def release_throttled(self, chunk_id: str, *, epoch: int, route_id: str, route_token: str) -> bool:
        view = self.chunks.get(chunk_id)
        if self.down:
            raise HubClientError("fake hub is down")
        if (
            view is None
            or view.route_id != route_id
            or view.route_runner_id != self._caller()
            or view.status != ChunkStatus.RUNNING
            or view.latest_epoch != epoch
            or chunk_id in self.release_refused
        ):
            self.releases.append(ReleaseCall(chunk_id, epoch, route_token, "throttled"))
            return False
        self.chunks[chunk_id] = replace(
            view,
            status=ChunkStatus.READY,
            route_id=None,
            route_runner_id=None,
            route_workspace_id=None,
            route_environment_ids=None,
        )
        self.releases.append(ReleaseCall(chunk_id, epoch, route_token, "throttled"))
        return True


class FakeProvider(checks.CheckOperations):
    """A scriptable :class:`IWorkspaceProvider` over a fixed pool of workdirs.

    ``repos`` scripts the per-env manifest, defaulting to the stock ``toy-api`` repo.
    """

    _DEFAULT_REPOS = (("toy-api", "file:///origins/toy-api.git"),)

    def __init__(
        self,
        pool: dict[str, str],
        *,
        refuse: bool = False,
        prepare_fail: bool = False,
        repos: dict[str, Sequence[tuple[str, str]]] | None = None,
        spawn_root: str = "",
        honors_targets: bool = True,
        inspection: checks.ICheckInspection | None = None,
    ) -> None:
        super().__init__(inspection)
        self._pool = pool  # env_id -> workdir
        self._spawn_root = spawn_root
        self.refuse = refuse
        self.prepare_fail = prepare_fail
        self._honors_targets = honors_targets
        self.released: list[str] = []
        #: The targets each acquire named, in call order.
        self.acquired_targets: list[tuple[WorktreeTarget, ...]] = []
        self._repos = {env: tuple(entries) for env, entries in (repos or {}).items()}

    def spawn_root(self) -> str:
        return self._spawn_root

    def capacity(self) -> int:
        return len(self._pool)

    def claim_limit(self) -> int:
        return 1

    def pool(self) -> tuple[str, ...]:
        return tuple(self._pool)

    def environment_workdirs(self) -> dict[str, str]:
        return dict(self._pool)

    def honors_targets(self) -> bool:
        return self._honors_targets

    def acquire(
        self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget] = ()
    ) -> list[AcquiredEnvironment]:
        self.acquired_targets.append(tuple(targets))
        if self.refuse:
            raise WorkspaceAcquisitionError("refused (scripted)")
        if self.prepare_fail:
            raise EnvironmentPreparationError("reset step failed (scripted)", environment_id="e1", step="checkout-base")
        free = [(e, wd) for e, wd in self._pool.items() if e not in set(held_ids)]
        if len(free) < count:
            raise WorkspaceAcquisitionError(f"need {count}, {len(free)} free")
        return [AcquiredEnvironment(environment_id=e, workdir=wd) for e, wd in free[:count]]

    def release(self, environment_id: str) -> None:
        self.released.append(environment_id)

    def repos(self, environment_id: str) -> list[RepoBinding]:
        if environment_id not in self._pool:
            return []
        entries = self._repos.get(environment_id, self._DEFAULT_REPOS)
        return [
            RepoBinding(environment_id=environment_id, name=name, relpath=name, origin_url=origin)
            for name, origin in entries
        ]


class FakeTranscriptSource:
    """A scriptable :class:`IHarnessTranscriptSource`: canned batches, raw lines, tail
    positions, sizes, and context sizes by session id — unscripted reads as
    ``not_found``/*unmeasurable*. ``read_raw_lines`` ignores ``start``/``end``; script
    ``lines_by_session`` with the exact range-scoped lines a call should return."""

    def __init__(
        self,
        batches_by_session: dict[str, TranscriptBatch] | None = None,
        lines_by_session: dict[str, list[str]] | None = None,
        tail_positions_by_session: dict[str, TranscriptPosition] | None = None,
        sizes_by_session: dict[str, int] | None = None,
        context_tokens_by_session: dict[str, int] | None = None,
    ) -> None:
        self._batches = batches_by_session or {}
        self._lines = lines_by_session or {}
        self._tail_positions = tail_positions_by_session or {}
        self._sizes = sizes_by_session or {}
        self._context_tokens = context_tokens_by_session or {}
        self.turns_since_calls: list[tuple[str, str | None, TranscriptPosition | None]] = []
        self.read_raw_lines_calls: list[tuple[str, TranscriptPosition | None, TranscriptPosition | None]] = []
        self.read_raw_lines_cwds: list[str | None] = []
        self.size_bytes_calls: list[str] = []
        self.size_bytes_cwds: list[str | None] = []
        self.context_tokens_calls: list[str] = []

    def script_batch(self, session_id: str, batch: TranscriptBatch) -> None:
        """Answer ``turns_since`` for ``session_id`` with ``batch`` from now on."""
        self._batches[session_id] = batch

    def script_tail_position(self, session_id: str, position: TranscriptPosition) -> None:
        """Answer ``tail_position`` for ``session_id`` with ``position`` from now on."""
        self._tail_positions[session_id] = position

    def at_root(self, root: str | None) -> IHarnessTranscriptSource:
        return self

    def turns_since(
        self, session_id: str, *, spawn_cwd: str | None, since: TranscriptPosition | None
    ) -> TranscriptBatch:
        self.turns_since_calls.append((session_id, spawn_cwd, since))
        if session_id in self._batches:
            return self._batches[session_id]
        return TranscriptBatch(
            session_id=session_id,
            available=False,
            reason="not_found",
            turns=[],
            unlinked_sidechains=[],
            next_position=None,
            complete=True,
            truncated=False,
            sidechain_truncated=False,
            normalizer_version="fake/1",
            harness_version=None,
        )

    def read_raw_lines(
        self,
        session_id: str,
        *,
        spawn_cwd: str | None,
        start: TranscriptPosition | None = None,
        end: TranscriptPosition | None = None,
    ) -> list[str]:
        self.read_raw_lines_calls.append((session_id, start, end))
        self.read_raw_lines_cwds.append(spawn_cwd)
        return list(self._lines.get(session_id, []))

    def tail_position(self, session_id: str, *, spawn_cwd: str | None) -> TranscriptPosition | None:
        return self._tail_positions.get(session_id)

    def size_bytes(self, session_id: str, *, spawn_cwd: str | None) -> int | None:
        self.size_bytes_calls.append(session_id)
        self.size_bytes_cwds.append(spawn_cwd)
        return self._sizes.get(session_id)

    def context_tokens(self, session_id: str, *, spawn_cwd: str | None) -> int | None:
        self.context_tokens_calls.append(session_id)
        return self._context_tokens.get(session_id)


class FakeArchivedTranscriptRepository:
    """A scriptable :class:`IReadArchivedTranscriptRepository` — one canned
    :class:`ArchivedTranscript` per ``(chunk_id, node_id, epoch)`` key. An unscripted key
    reads as ``status="empty"``, so a test only names the leases it cares about."""

    def __init__(self, by_key: dict[tuple[str, str, int], ArchivedTranscript] | None = None) -> None:
        self._by_key = by_key or {}
        self.calls: list[tuple[str, str, int]] = []

    def read_turns(self, *, chunk_id: str, node_id: str, epoch: int) -> ArchivedTranscript:
        key = (chunk_id, node_id, epoch)
        self.calls.append(key)
        if key in self._by_key:
            return self._by_key[key]
        return ArchivedTranscript(status="empty", turns=[], truncated=False)


class StaticTranscriptRepositoryResolver:
    """A stub :class:`ITranscriptRepositoryResolver` returning the same repository regardless
    of harness id — the shape a test driving exactly one recorded owner needs."""

    def __init__(self, repository: IReadTranscriptRepository) -> None:
        self._repository = repository

    def transcript_repository(self, harness_id: str) -> IReadTranscriptRepository:
        return self._repository


class FailingIdentityHandle:
    """A genuine :class:`PendingWorkerHandle` whose identity never arrives — every
    other fake harness returns an already-identified :class:`WorkerHandle`, so this is the
    one way a test drives ``Spawner.spawn``'s ``WorkerIdentityError`` branch. OS facts are
    recorded, never inferred; ``confirm_durable`` counts its own calls."""

    def __init__(self, *, pid: int, process_start_time: str, pgid: int) -> None:
        self.pid = pid
        self.process_start_time = process_start_time
        self.pgid = pgid
        self.confirm_durable_calls = 0
        self.awaited_timeouts: list[float] = []

    def confirm_durable(self) -> None:
        self.confirm_durable_calls += 1

    def await_identity(self, timeout: float) -> WorkerHandle:
        self.awaited_timeouts.append(timeout)
        raise WorkerIdentityError("fake: identity never arrived")


class FakeHarness:
    """A scriptable :class:`IHarnessAdapter`: canned spawn handle + verdict.

    ``usage`` is the blanket reply; ``usage_by_kind`` overrides it per kind.
    """

    def __init__(
        self,
        *,
        handle: WorkerHandle,
        verdict: str | None,
        assessment: str = "",
        usage: UsageSample | None = None,
        usage_by_kind: dict[str, UsageSample | None] | None = None,
        transcript_usage: UsageSample | None = None,
        observed_model: str | None = None,
        transcript_source: IHarnessTranscriptSource | None = None,
        judge_side_effect: Callable[[], None] | None = None,
        judge_pid: int = 8888,
        judge_pgid: int | None = None,
        judge_process_start_time: str = "judge-start",
        judge_output: str = "<judged output>",
        judge_output_usable: bool = True,
        identity_failures: int = 0,
        resume_process_start_time: str = "resume-start",
        usage_limit: UsageLimit | None = None,
        usage_limit_from_call: int = 1,
        overload: ProviderOverload | None = None,
        overload_from_call: int = 1,
    ) -> None:
        self._handle = handle
        self.verdict = verdict
        # `observe_execution`'s scripted answer; a test reassigns it between ticks.
        self.execution_observation = ExecutionObservation.unknown("fake harness scripts no observation")
        self.observation_requests: list[ExecutionObservationRequest] = []
        # Scripted: the first N `spawn` calls return a `FailingIdentityHandle`
        # instead of an already-identified one; 0 (default) never fails, unchanged from before.
        self._identity_failures_remaining = identity_failures
        self.failing_identity_handles: list[FailingIdentityHandle] = []
        # The detached elicitation's own (pid, start_time) — distinct from
        # `handle`'s worker pid by default, so a probe scripted around the worker's liveness
        # never accidentally also governs the elicitation's.
        self._judge_pid = judge_pid
        # Defaults to `judge_pid`: a real launch's pgid always equals its own pid;
        # an explicit `judge_pgid=None` opts a test back into the "unset" shape.
        self._judge_pgid = judge_pgid if judge_pgid is not None else judge_pid
        self._judge_process_start_time = judge_process_start_time
        # What `judge` writes to its `output_path` — content is irrelevant to this fake's
        # own `parse_verdict`/`parse_usage`/`parse_assessment`, which ignore it (they read
        # `self.verdict`/`self.usage`/`self.assessment` instead), but a collect pass must
        # find a non-empty, readable file to know the launch actually landed something.
        self.judge_output = judge_output
        # `has_usable_output`'s scripted reply — True by default so
        # every existing script's judged output reads as usable without opting in; a test
        # simulating a killed-mid-write elicitation sets this False instead of writing real
        # malformed JSON, since this fake's `parse_verdict`/`parse_usage` never inspect content.
        self.judge_output_usable = judge_output_usable
        # Fires inside `judge()`, before its reply is returned — lets a test express "the
        # worker asked instead of returning a verdict" (e.g. `store.record_ask(...)`).
        self._judge_side_effect = judge_side_effect
        self.assessment = assessment
        self.usage = usage
        self.usage_by_kind = usage_by_kind
        # The envelope-less fallback's own reply — distinct from `usage` so a test can
        # script "no envelope, but the transcript sums to this" without the two colliding.
        self.transcript_usage = transcript_usage
        # `observed_model`'s own scripted reply — `None` by default, so a
        # test that doesn't care about the observation seam reads exactly as before.
        self._observed_model = observed_model
        self.observed_model_calls: list[tuple[str, ...]] = []
        # Each `sum_transcript_usage` call's passed-through observation, in call order.
        self.sum_observed: list[str | None] = []
        self.needs_usage_transcript_calls: list[tuple[str, str | None]] = []
        # Each `parse_usage` call's `transcript_lines`, in call order.
        self.parse_transcript_lines: list[tuple[str, ...]] = []
        # Each `parse_usage` / `sum_transcript_usage` call's invocation window, in call order.
        self.parse_windows: list[tuple[datetime | None, datetime | None]] = []
        self.sum_windows: list[tuple[datetime | None, datetime | None]] = []
        self.spawns: list[tuple[Envelope, WorkerPreamble]] = []
        self.resume_froms: list[str | None] = []  # `resume_from` as seen by each spawn
        self.judged: list[tuple[str, str, str]] = []
        self.judge_output_paths: list[str] = []  # one entry per judge (launch) call
        self.orphaned: list[str] = []  # each `orphan` call's session id, in call order
        self.orphan_error: Exception | None = None  # raised by `orphan` when set
        self.reconciled: list[tuple[str, ...]] = []  # each `reconcile` call's session ids, in call order
        self.reconcile_stops = 0  # the turns each `reconcile` call reports it stopped
        self.judge_preambles: list[WorkerPreamble | None] = []  # one entry per judge call
        self.resumed: list[tuple[str, str, str]] = []  # (session_cwd, session_id, message)
        self.resumed_identity: list[tuple[WorkerPreamble | None, str]] = []  # (preamble, chunk_id) per resume
        self.resume_pid = 4321
        # Defaults to `resume_pid`, mirroring `judge_pgid`: an explicit assignment
        # opts a test into a resume whose real group differs from its pid.
        self.resume_pgid: int | None = None
        # A resume launches deferred like a fresh spawn or judge — mirrors
        # `FailingIdentityHandle`'s own `confirm_durable`-counting shape.
        self.resume_process_start_time = resume_process_start_time
        self.resume_confirm_durable_calls = 0
        # The (model, effort) each invocation was handed — one entry per
        # call, for per-call-site assertions.
        self.spawn_model_effort: list[tuple[str | None, str | None]] = []
        self.judge_model_effort: list[tuple[str | None, str | None]] = []
        self.resume_models: list[str | None] = []
        self.resume_efforts: list[str | None] = []
        # The compaction window each invocation was handed — one entry per
        # call, mirroring the effort lists above.
        self.spawn_compaction_windows: list[str | None] = []
        self.judge_compaction_windows: list[str | None] = []
        self.resume_compaction_windows: list[str | None] = []
        self.usage_models: list[str | None] = []
        # The (model, effort) each `resume_command` composition was handed.
        self.resume_command_config: list[tuple[str | None, str | None]] = []
        # Scripted `resolve_model`/`resolve_effort` replies; default echoes
        # the input verbatim for a test that doesn't care about resolution.
        self.resolved_model = "fake-model"
        # `resolve_model_strict`'s own scripted reply, independent of `resolved_model` above, so a
        # test can script "resolves nothing strictly, but still has an adapter default" for skip cases.
        self.resolved_model_strict: str | None = "fake-model"
        self.harness_version: str | None = None
        # Every `observe_version` call, counted: the real probe spawns the harness binary, so
        # a test can assert a tick hoists it rather than paying it per outbound call.
        self.version_probes = 0
        # `resolvable_tier_ids`'s scripted reply; default echoes a single
        # fake tier so a capability-snapshot test sees a non-empty list without opting in.
        self.tier_ids: tuple[str, ...] = ("fake-tier",)
        # `supported_models`'s scripted reply: empty, so a capability report carries none unless a test opts in.
        self.supported: tuple[str, ...] = ()
        self.resolved_effort: str | None = None
        self.resolved_compaction_window: str | None = None
        # Scriptable, not the null source; defaults to an empty
        # `FakeTranscriptSource` (every session `not_found`, no lines, no size).
        self._transcript_source: IHarnessTranscriptSource = transcript_source or FakeTranscriptSource()
        #: Whether each spawn, judge and resume was launched marked as a fleet session, in order.
        self.launched_marked: list[bool] = []
        # Scripted `classify_usage_limit` reply — `None` (the default)
        # classifies every invocation as not usage-limited, unchanged from before this slice.
        # `usage_limit_from_call` (1-indexed) lets a test script a worker-generation exit as
        # unlimited but its later judge elicitation as limited, or vice versa.
        self.usage_limit = usage_limit
        self.usage_limit_from_call = usage_limit_from_call
        self.usage_limit_calls: list[tuple[str, tuple[str, ...]]] = []
        # Scripted `classify_provider_overload` reply — `None` (the default)
        # classifies every invocation as not overloaded, mirroring `usage_limit` above.
        self.overload = overload
        self.overload_from_call = overload_from_call
        self.overload_calls: list[tuple[str, tuple[str, ...]]] = []

    def spawn(
        self,
        envelope: Envelope,
        preamble: WorkerPreamble,
        session_hint: str | None,
        resume_from: str | None = None,
        *,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> PendingWorkerHandle:
        if session_settings is not None:
            model, effort, compaction_window = (
                session_settings.model,
                session_settings.effort,
                session_settings.compaction_window,
            )
            self.launched_marked.append(session_settings.environment.fleet_session)
        self.spawns.append((envelope, preamble))
        self.resume_froms.append(resume_from)
        self.spawn_model_effort.append((model, effort))
        self.spawn_compaction_windows.append(compaction_window)
        if self._identity_failures_remaining > 0:
            self._identity_failures_remaining -= 1
            failing = FailingIdentityHandle(
                pid=self._handle.pid, process_start_time=self._handle.process_start_time, pgid=self._handle.pid
            )
            self.failing_identity_handles.append(failing)
            return failing
        # Mirrors the real in-place adapter contract: a resume continues
        # under the SAME id given; a fresh spawn keeps the scripted-handle behavior.
        session_id = resume_from if resume_from is not None else self._handle.session_id
        # A `WorkerHandle` IS a `PendingWorkerHandle` — already identified, since this
        # fake, like every real binding today, knows its session id at "launch".
        return WorkerHandle(
            session_id=session_id,
            pid=self._handle.pid,
            process_start_time=self._handle.process_start_time,
            pgid=self._handle.pid,
        )

    def honors_session_hint(self) -> bool:
        return True

    def judge(
        self,
        session_cwd: str,
        session_id: str,
        judgement_prompt: str,
        output_path: str,
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        effort: str | None = None,
        model: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> WorkerHandle:
        if session_settings is not None:
            model, effort, compaction_window = (
                session_settings.model,
                session_settings.effort,
                session_settings.compaction_window,
            )
            self.launched_marked.append(session_settings.environment.fleet_session)
        self.judged.append((session_cwd, session_id, judgement_prompt))
        self.judge_preambles.append(preamble)
        self.judge_model_effort.append((model, effort))
        self.judge_compaction_windows.append(compaction_window)
        self.judge_output_paths.append(output_path)
        # The side effect fires at LAUNCH, before the handle is returned — a test wanting
        # "the worker asked instead of returning a verdict" scripts it here: the ask is
        # recorded during the launch pass, and the collect half parses `verdict` off the file.
        if self._judge_side_effect is not None:
            self._judge_side_effect()
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(self.judge_output)
        return WorkerHandle(
            session_id=self._handle.session_id,
            pid=self._judge_pid,
            process_start_time=self._judge_process_start_time,
            pgid=self._judge_pgid,
        )

    def resume_with_message(
        self,
        session_cwd: str,
        session_id: str,
        message: str,
        stdout_path: str = "",
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> ResumeHandle:
        if session_settings is not None:
            model, effort, compaction_window = (
                session_settings.model,
                session_settings.effort,
                session_settings.compaction_window,
            )
            self.launched_marked.append(session_settings.environment.fleet_session)
        self.resumed.append((session_cwd, session_id, message))
        self.resume_models.append(model)
        self.resume_efforts.append(effort)
        self.resume_compaction_windows.append(compaction_window)
        # Captured separately so existing 3-tuple unpackers of `.resumed` keep working while
        # resume-identity assertions can read the preamble/chunk_id the caller supplied.
        self.resumed_identity.append((preamble, chunk_id))
        pgid = self.resume_pgid if self.resume_pgid is not None else self.resume_pid
        return ResumeHandle(
            pid=self.resume_pid,
            pgid=pgid,
            process_start_time=self.resume_process_start_time,
            confirm_durable=self._resume_confirm_durable,
        )

    def _resume_confirm_durable(self) -> None:
        self.resume_confirm_durable_calls += 1

    def resume_command(
        self,
        session_cwd: str,
        session_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        attended: bool = False,
    ) -> str:
        self.resume_command_config.append((model, effort))
        flags = "".join(f" --{name} {value}" for name, value in (("model", model), ("effort", effort)) if value)
        return f"cd {session_cwd} && claude --resume {session_id}{flags}"

    def orphan(self, session_id: str) -> None:
        self.orphaned.append(session_id)
        if self.orphan_error is not None:
            raise self.orphan_error

    def reconcile(self, session_ids: Sequence[str]) -> int:
        self.reconciled.append(tuple(session_ids))
        return self.reconcile_stops

    def identity_env(self, preamble: WorkerPreamble, chunk_id: str, session_id: str) -> dict[str, str]:
        # Mirrors the real adapter's shape: BLIZZARD_* identity on top of an
        # allowlisted-base stand-in, plus vars a takeover must NOT forward (TERM, a secret).
        return {
            "PATH": "/daemon/venv/bin:/usr/bin",
            "HOME": "/daemon/home",
            "TERM": "daemon-term",
            "FAKE_PASSTHROUGH_SECRET": "should-never-leave-the-daemon",
            "BLIZZARD_ENV_IDS": ",".join(e.environment_id for e in preamble.environments),
            "BLIZZARD_ENV_WORKDIRS": ",".join(e.workdir for e in preamble.environments),
            "BLIZZARD_SESSION_ID": session_id,
            "BLIZZARD_CHUNK_ID": chunk_id,
            "BLIZZARD_LEASE_ID": preamble.lease_id,
            "BLIZZARD_RUNNER_URL": preamble.local_api_url,
            "BLIZZARD_LEASE_TOKEN": preamble.lease_token,
        }

    def resolve_model(self, preferences: Sequence[str]) -> str:
        return self.resolved_model

    def resolve_model_strict(self, preferences: Sequence[str]) -> str | None:
        return self.resolved_model_strict

    def resolve_effort(self, value: str | None) -> str | None:
        return self.resolved_effort if self.resolved_effort is not None else value

    def resolve_compaction_window(self, value: str | None) -> str | None:
        return self.resolved_compaction_window if self.resolved_compaction_window is not None else value

    def resolvable_tier_ids(self) -> tuple[str, ...]:
        return self.tier_ids

    def supported_models(self) -> tuple[str, ...]:
        return self.supported

    def launch_settings(
        self,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        *,
        prompt_prefix: str = "",
    ) -> SessionSettings:
        return SessionSettings(
            model,
            effort,
            compaction_window,
            environment=SessionEnvironment((), "/bin/bash"),
            prompt_prefix=prompt_prefix,
        )

    def observe_version(self) -> str | None:
        self.version_probes += 1
        return self.harness_version

    def parse_verdict(self, output: str) -> str | None:
        return self.verdict

    def has_usable_output(self, output: str) -> bool:
        return self.judge_output_usable

    def parse_assessment(self, output: str) -> str:
        return self.assessment

    def needs_usage_transcript(self, output: str, *, model: str | None = None) -> bool:
        # Mirrors a binding with no configured default of its own: an
        # unresolved `model` always needs the observation; a resolved one never does.
        self.needs_usage_transcript_calls.append((output, model))
        return model is None

    def parse_usage(
        self,
        output: str,
        kind: UsageKind,
        *,
        model: str | None = None,
        transcript_lines: Sequence[str] = (),
        invocation_start: datetime | None = None,
        invocation_end: datetime | None = None,
    ) -> UsageSample | None:
        self.parse_windows.append((invocation_start, invocation_end))
        self.usage_models.append(model)
        self.parse_transcript_lines.append(tuple(transcript_lines))
        if self.usage_by_kind is not None and kind in self.usage_by_kind:
            return self.usage_by_kind[kind]
        return self.usage

    def observed_model(self, lines: Sequence[str]) -> str | None:
        self.observed_model_calls.append(tuple(lines))
        return self._observed_model

    def launched_effort(self, model: str | None, effort: str | None) -> str | None:
        del model
        return effort or None

    def sum_transcript_usage(
        self,
        lines: Sequence[str],
        kind: UsageKind,
        *,
        model: str | None = None,
        observed: str | None = None,
        invocation_start: datetime | None = None,
        invocation_end: datetime | None = None,
    ) -> UsageSample:
        self.sum_windows.append((invocation_start, invocation_end))
        self.usage_models.append(model)
        self.sum_observed.append(observed)
        return self.transcript_usage or UsageSample(
            kind=kind,
            model="fake-model",
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=None,
        )

    def transcript_source(self) -> IHarnessTranscriptSource:
        return self._transcript_source

    def observe_execution(self, request: ExecutionObservationRequest) -> ExecutionObservation:
        """The scripted :attr:`execution_observation` — ``unknown`` until a test sets one — recording each request."""
        self.observation_requests.append(request)
        return self.execution_observation

    def classify_usage_limit(self, output: str, lines: Sequence[str], now: datetime) -> UsageLimit | None:
        del now
        self.usage_limit_calls.append((output, tuple(lines)))
        if len(self.usage_limit_calls) < self.usage_limit_from_call:
            return None
        return self.usage_limit

    def classify_provider_overload(self, output: str, lines: Sequence[str]) -> ProviderOverload | None:
        self.overload_calls.append((output, tuple(lines)))
        if len(self.overload_calls) < self.overload_from_call:
            return None
        return self.overload


class TieredFakeHarness(FakeHarness):
    """A :class:`FakeHarness` whose ``resolve_model``/``resolve_model_strict`` do a real,
    left-to-right lookup against ``tiers`` — the second, differently-tiered adapter
    multi-harness selection needs to prove against, since today's single-adapter fleet
    cannot exercise it natively."""

    def __init__(self, *, tiers: dict[str, str], handle: WorkerHandle, default: str = "fake-model") -> None:
        super().__init__(handle=handle, verdict=None)
        self._tiers = tiers
        self.resolved_model = default
        self.tier_ids = tuple(tiers.keys())

    def resolve_model_strict(self, preferences: Sequence[str]) -> str | None:
        for entry in preferences:
            if entry in self._tiers:
                return self._tiers[entry]
        return None

    def resolve_model(self, preferences: Sequence[str]) -> str:
        return self.resolve_model_strict(preferences) or self.resolved_model


class FakeSubscriptionSampler:
    """A scriptable :class:`ISubscriptionSampler`: a canned snapshot reply,
    or a scripted raise. ``sample_calls`` counts every call, for cadence asserts."""

    def __init__(
        self,
        *,
        snapshot: ExternalSubscriptionUsageSnapshot | None = None,
        miss_reason: SampleMissReason = SampleMissReason.ENDPOINT_UNREACHABLE,
        raises: Exception | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.miss_reason = miss_reason
        self.raises = raises
        self.sample_calls = 0

    def sample(self) -> ExternalSubscriptionUsageSnapshot | SampleMiss:
        self.sample_calls += 1
        if self.raises is not None:
            raise self.raises
        if self.snapshot is not None:
            return self.snapshot
        return SampleMiss(self.miss_reason)


_fake_subscription_sampler_conforms: type[ISubscriptionSampler] = FakeSubscriptionSampler


class FakeCredentialRenewer:
    """A scriptable :class:`ICredentialRenewer`: a canned due answer and a canned outcome.
    ``due_calls`` and ``renew_calls`` count every call, so a test can prove which half of the
    seam was reached; ``on_renew`` runs inside ``renew()`` (to block it, or to observe the store)."""

    def __init__(
        self,
        *,
        due: bool = True,
        outcome: RenewalOutcome | None = None,
        on_renew: Callable[[], None] | None = None,
    ) -> None:
        self.due = due
        self.outcome = outcome if outcome is not None else RenewalOutcome(RenewalResult.RENEWED)
        self.on_renew = on_renew
        self.due_calls = 0
        self.renew_calls = 0

    def renewal_due(self) -> bool:
        self.due_calls += 1
        return self.due

    def renew(self) -> RenewalOutcome:
        self.renew_calls += 1
        if self.on_renew is not None:
            self.on_renew()
        return self.outcome


_fake_credential_renewer_conforms: type[ICredentialRenewer] = FakeCredentialRenewer


class FakeProbe:
    """A scriptable :class:`IProcessProbe`: an explicit set of live (pid, start), plus an
    explicit set of process groups still holding a live member (``groups_alive``) — the
    ``group_alive`` probe a dead-leader-with-live-descendants scenario scripts independently
    of any single pid's own liveness."""

    def __init__(self, alive: set[tuple[int, str | None]] | None = None, groups_alive: set[int] | None = None) -> None:
        self.alive: set[tuple[int, str | None]] = alive if alive is not None else set()
        self.groups_alive: set[int] = groups_alive if groups_alive is not None else set()
        self.killed: list[int] = []
        self.killed_groups: list[int] = []
        self.interrupted_groups: list[int] = []
        # Every call, counted — a test proving a caller never re-probes a launcher's
        # own already-recorded start time (e.g. `src/winter_fleet/runner/lifecycle/dormant.py::_wake`) reads this directly.
        self.start_time_calls: list[int] = []

    def start_time(self, pid: int) -> str | None:
        self.start_time_calls.append(pid)
        for p, st in self.alive:
            if p == pid:
                return st
        return None

    def is_alive(self, pid: int, process_start_time: str) -> bool:
        return (pid, process_start_time) in self.alive

    def group_alive(self, pgid: int) -> bool:
        return pgid in self.groups_alive

    def kill(self, pid: int) -> None:
        self.killed.append(pid)
        self.alive = {(p, st) for (p, st) in self.alive if p != pid}

    def kill_group(self, pgid: int) -> None:
        self.killed_groups.append(pgid)
        self.groups_alive.discard(pgid)

    def interrupt_group(self, pgid: int) -> None:
        self.interrupted_groups.append(pgid)


class FakeWorktreeGit:
    """A scriptable :class:`IWorktreeGit`: a canned verify verdict, records every call.

    ``verified`` is a single bool or a ``{origin_url: bool}`` mapping; an absent key
    defaults ``True``."""

    def __init__(self, verified: bool | dict[str, bool] = True) -> None:
        self._verified = verified
        self.verified_calls: list[tuple[str, str, str]] = []

    def verify(self, origin_url: str, branch: str, commit: str) -> bool:
        self.verified_calls.append((origin_url, branch, commit))
        if isinstance(self._verified, dict):
            return self._verified.get(origin_url, True)
        return self._verified


class FakeCheckRunner:
    """A scriptable :class:`~winter_fleet.runner.lifecycle.judgement.check_runner.ICheckRunner`: canned outcomes
    per command, records every call.

    ``outcomes`` maps a command to its :class:`CheckOutcome`; unlisted returns ``default``."""

    def __init__(self, outcomes: dict[str, CheckOutcome] | None = None, *, default: CheckOutcome | None = None) -> None:
        self._outcomes = outcomes or {}
        self._default = default if default is not None else CheckOutcome(passed=True, output_tail="")
        self.calls: list[tuple[str, str, int]] = []

    def run(self, command: str, cwd: str, timeout: int) -> CheckOutcome:
        self.calls.append((command, cwd, timeout))
        return self._outcomes.get(command, self._default)


#: The workspace id a test context's single workspace carries.
TEST_WORKSPACE_ID = "ws1"

#: The project a test context's default binding serves, declared by its id.
FIXTURE_PROJECT_ID = "project-fixture"


def serving(
    *, project: str = FIXTURE_PROJECT_ID, workspace_id: str = TEST_WORKSPACE_ID
) -> tuple[BindingDeclaration, ...]:
    """A runner's bindings: one project bound to one workspace."""
    return (BindingDeclaration(project=project, workspace_id=workspace_id),)


def fixture_route(*, workspace_id: str = TEST_WORKSPACE_ID) -> RoutedBinding:
    """The default binding as the routing map resolves it — the project its entry names is itself."""
    return RoutedBinding(project=FIXTURE_PROJECT_ID, project_id=FIXTURE_PROJECT_ID, workspace_id=workspace_id)


def single_workspace(
    provider: IWorkspaceProvider,
    *,
    workspace_id: str = TEST_WORKSPACE_ID,
    spawn_root: str | None = None,
    prompt: str = "",
) -> WorkspaceRegistry:
    """A registry of one workspace over ``provider``, spawning in ``spawn_root`` (the provider's own when ``None``)."""
    return WorkspaceRegistry(
        [
            WorkspaceEntry(
                workspace_id,
                provider,
                spawn_root=provider.spawn_root() if spawn_root is None else spawn_root,
                prompt=prompt,
            )
        ]
    )


def make_context(
    store: SqlAlchemyRunnerStore,
    *,
    hub: FakeHub,
    provider: IWorkspaceProvider,
    harness: FakeHarness,
    probe: FakeProbe,
    worktree_git: FakeWorktreeGit | None = None,
    check_runner: FakeCheckRunner | None = None,
    clock: FixedClock | None = None,
    config: LoopConfig | None = None,
    events: EventBroker | None = None,
    subscriptions: tuple[ResolvedSubscription, ...] = (),
    chunk_views: IChunkViews | None = None,
    harness_versions: HarnessVersionCache | None = None,
    harness_health: HarnessHealthCache | None = None,
    marks: MarkReports | None = None,
    worker_scratch: WorkerScratchDirs | None = None,
    registered: bool = True,
    identity_verdict: IdentityVerdictHolder | None = None,
    hub_token: HubTokenHolder | None = None,
    workspaces: IWorkspaces | None = None,
    spawn_root: str | None = None,
    workspace_prompt: str = "",
) -> LoopContext:
    """Assemble a :class:`LoopContext` from a real store and injected fakes.

    ``workspaces`` defaults to one workspace, ``ws1``, over ``provider``, spawning in ``spawn_root`` (the provider's
    own when ``None``) with ``workspace_prompt`` as its standing prompt.

    ``chunk_views`` defaults to a fresh :class:`ReadThroughChunkViews` over ``hub`` — a step driven directly
    (not through ``tick()``) reads the hub on every ``get()``. ``registered`` seeds the store's identity row and
    the holder with ``hub``'s runner id; ``False`` leaves the runner never registered."""
    resolved_config = (
        config
        if config is not None
        else LoopConfig(
            runner_name="r1",
            runner_id=store.connections.runner_id or FIXTURE_RUNNER_ID,
            bindings=serving(),
            agents=1,
        )
    )
    if resolved_config.bindings is None and resolved_config.projects is None:
        # A runner declaring nothing claims nothing: the default binding gives it one project to claim for.
        resolved_config = replace(resolved_config, bindings=serving(), agents=resolved_config.agents or 1)
    if not resolved_config.runner_id:
        # The runner the store is bound to — the fixture runner, whose token the fake hub holds.
        resolved_config = replace(resolved_config, runner_id=store.connections.runner_id or FIXTURE_RUNNER_ID)
    # A verdict handed in gates the hub as a hosted runner's is; with none, the runner is matched and ungated.
    _verdict = identity_verdict if identity_verdict is not None else matched_verdict()
    hub.binding_store = store
    _hub: IHubClient = VerifiedHubClient(hub, _verdict) if identity_verdict is not None else hub
    _chunk_views: IChunkViews = chunk_views if chunk_views is not None else ReadThroughChunkViews(hub=_hub)
    _workspaces = (
        workspaces
        if workspaces is not None
        else single_workspace(provider, spawn_root=spawn_root, prompt=workspace_prompt)
    )
    _harnesses = HarnessRegistry(
        {
            CLAUDE_CODE_HARNESS_ID: HarnessBinding(
                adapter=harness, transcript_source=harness.transcript_source(), execution_observation=harness
            )
        }
    )
    # A FakeHarness always carries a transcript source.
    _transcripts_wired = True
    _probe: IProcessProbe = probe
    _wt: IWorktreeGit = worktree_git if worktree_git is not None else FakeWorktreeGit()
    _check_runner: ICheckRunner = check_runner if check_runner is not None else FakeCheckRunner()
    _clock: IClock = clock if clock is not None else FixedClock(datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC))
    _files = WorkerStdoutFiles(resolved_config.worker_stdout_dir, store)
    # Load-bearing — unlike `worker_stdout_dir`, never the empty-disables convention,
    # so an unset config falls back to a fresh throwaway directory rather than "" (which
    # would make every `FakeHarness.judge` write raise `IsADirectoryError`/`FileNotFoundError`).
    # The fallback directory is removed when its `ElicitationFiles` is discarded — derived contexts
    # (`dataclasses.replace`) share that instance, so it outlives any one `LoopContext`.
    _fallback_root = None if resolved_config.elicitation_output_dir else tempfile.mkdtemp(prefix="blizzard-elicit-")
    _elicitation_root = resolved_config.elicitation_output_dir or _fallback_root or ""
    _elicitation_files = ElicitationFiles(_elicitation_root)
    if _fallback_root is not None:
        weakref.finalize(_elicitation_files, shutil.rmtree, _fallback_root, ignore_errors=True)
    _stores = make_stores(store)
    _identity = RunnerIdentityHolder()
    if registered:
        seeded = RunnerIdentity(
            runner_id=hub.default_runner_id, runner_name=resolved_config.runner_name, registered_at=REGISTERED_AT
        )
        store.record_runner_identity(seeded)
        _identity.hold(seeded)
        if resolved_config.bindings and store.served_projects_answer() is None:
            # The hub's answer to the declaration, as the registration records it: each entry names itself.
            record_served_answer(
                store,
                [ServedProject(entry=b.project, project_id=b.project) for b in resolved_config.bindings],
                at=REGISTERED_AT,
            )
    publisher = RunnerEventPublisher(events, FIXTURE_RUNNER_ID) if events is not None else None
    context = LoopContext(
        flags=fleet_flags(),
        marks=marks if marks is not None else mark_reports(),
        shell_runs=ShellRuns(CHECKS),
        stores=_stores,
        host_stores=make_host_stores(store, _clock),
        clock=_clock,
        hub=_hub,
        identity=_identity,
        token_identity=hub,
        identity_verdict=_verdict,
        hub_token=hub_token if hub_token is not None else fixed_hub_token(),
        chunk_views=_chunk_views,
        workspaces=_workspaces,
        process=_probe,
        subscriptions=subscriptions,
        worktree_git=_wt,
        check_runner=_check_runner,
        config=resolved_config,
        worker_files=_files,
        elicitation_files=_elicitation_files,
        worker_scratch=worker_scratch if worker_scratch is not None else WorkerScratchDirs(""),
        usage=UsageRecorder(
            leases=store,
            usage=store,
            clock=_clock,
            worker_files=_files,
            workspaces=_workspaces,
            harnesses=_harnesses,
            invocation_boundaries=store,
            transcripts_wired=_transcripts_wired,
            events=publisher,
        ),
        sessions=SessionResolver(
            leases=store,
            harnesses=_harnesses,
            transcripts_wired=_transcripts_wired,
        ),
        harness_selector=HarnessSelector(harnesses=_harnesses),
        env_release=EnvironmentRelease(environments=store, clock=_clock, workspaces=_workspaces, events=publisher),
        # Wired exactly when `harness` itself holds a transcript source, resolved once here;
        # `LoopContextFactory.build` always wires it, its graph's default harness being guarded to resolve one.
        transcripts_wired=_transcripts_wired,
        events=publisher,
        harnesses=_harnesses,
        pause=pause_service_over(_stores.pause, _clock, events=publisher),
        harness_versions=harness_versions,
        harness_health=harness_health,
    )
    return context


def fleet_flags(*, agent_access: bool = False) -> FlagsHolder:
    """A runner's flags under the packaged registry, as its hub's answer leaves them."""
    holder = FlagsHolder(resolve_flags(packaged_flag_registry(), "runner", {}).flags)
    holder.apply_fleet_answer({"agent-access": agent_access})
    return holder


def with_harness_sets(ctx: LoopContext, sets: HarnessSets) -> LoopContext:
    """``ctx`` owning ``sets``, its current-set members rebuilt from ``sets.current`` as the root rebuilds them."""
    current = sets.current
    return replace(
        ctx,
        harness_sets=sets,
        harnesses=current.registry,
        harness_selector=HarnessSelector(harnesses=current.registry, health=current.health),
        harness_versions=current.versions,
        harness_health=current.health,
        sessions=replace(
            ctx.sessions,
            harnesses=current.registry,
            transcript_for_lease=partial(lease_transcript_source, sets, ctx.stores.liveness),
        ),
        usage=replace(ctx.usage, invocation_registry=UsageRegistryLookup(sets, ctx.usage.harnesses)),
    )


def _default_harness_registry(harness: IHarnessAdapter | None) -> HarnessRegistry:
    """The single-``claude_code``-binding registry both helpers below default to — a fresh
    :class:`FakeHarness` unless the caller names its own."""
    _harness = (
        harness
        if harness is not None
        else FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict=None)
    )
    return HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=_harness, transcript_source=_harness.transcript_source())}
    )


def make_usage_recorder(
    store: IWriteRunnerStore, clock: IClock, *, harness: IHarnessAdapter | None = None
) -> UsageRecorder:
    """A recorder for a context assembled without :func:`make_context`, recording nowhere useful."""
    return UsageRecorder(
        leases=store,
        usage=store,
        clock=clock,
        worker_files=WorkerStdoutFiles("", store),
        workspaces=single_workspace(FakeProvider({})),
        harnesses=_default_harness_registry(harness),
        invocation_boundaries=store,
    )


def make_session_resolver(store: IReadRunnerStore, *, harness: IHarnessAdapter | None = None) -> SessionResolver:
    """A resolver for a context assembled without :func:`make_context`."""
    return SessionResolver(
        leases=store,
        harnesses=_default_harness_registry(harness),
    )


def make_envelope(
    chunk_id: str,
    node_name: str,
    *,
    node_id: str,
    choices: list[tuple[str, str]],
    produces: list[str | ProducesSpec] | None = None,
    epoch: int = 0,
    session: SessionMode | None = None,
    session_source: str | None = None,
    session_name: str | None = None,
    session_model: list[str] | None = None,
    session_harnesses: list[str] | None = None,
    session_effort: str | None = None,
    session_compaction_window: str | None = None,
    session_rotate: RotateBounds | None = None,
    checks: list[str] | None = None,
    checks_cwd: str | None = None,
    checks_timeout: int | None = None,
    time_limit_seconds: int | None = None,
    nudges: int | None = None,
    requires_checks: set[str] | None = None,
    graph_artifacts: list[GraphArtifact] | None = None,
    retries_max: int | None = 2,
    graph_name: str | None = None,
    work_refs: list[dict[str, str]] | None = None,
    acts_on_hub: bool = False,
) -> Envelope:
    """A minimal runner-node envelope for a step test.

    ``epoch`` defaults to 0 (never-leased); ``session`` defaults ``FRESH``; ``produces`` is a bare name
    (``kind=asset``) or explicit :class:`~winter_fleet.wire.graph.ProducesSpec`; ``graph_artifacts`` defaults empty;
    ``retries_max`` defaults to 2, with ``None`` modeling an omitted `retries:`."""
    from winter_fleet.foundation.node_steps import Executor, JudgedBy
    from winter_fleet.runner.node_steps.envelope import Choice

    gated = requires_checks or set()
    node = EnvelopeNode(
        node_id=node_id,
        node_name=node_name,
        executor=Executor.RUNNER,
        session=session if session is not None else SessionMode.FRESH,
        session_source=session_source,
        session_name=session_name,
        session_model=session_model or [],
        session_harnesses=session_harnesses or [],
        session_effort=session_effort,
        session_compaction_window=session_compaction_window,
        session_rotate=session_rotate,
        judged_by=JudgedBy.WORKER,
        retries_max=retries_max,
        checks=checks or [],
        checks_cwd=checks_cwd,
        checks_timeout=checks_timeout,
        time_limit_seconds=time_limit_seconds,
        nudges=nudges,
        acts_on_hub=acts_on_hub,
        produces=[p if isinstance(p, ProducesSpec) else ProducesSpec(name=p) for p in produces or []],
        choices=[Choice(name=n, description=d, requires_checks=n in gated) for n, d in choices],
    )
    return Envelope(
        chunk_id=chunk_id,
        graph_id="gr_test",
        graph_name=graph_name,
        epoch=epoch,
        node=node,
        prompt="commit('work')",
        judgement_prompt="Assess the build.",
        work_refs=work_refs or [],
        graph_artifacts=graph_artifacts or [],
    )


def claimed_outcome(
    chunk_id: str, envelope: Envelope, *, runner_id: str = "r1", route_token: str = "rtok_test"
) -> RouteClaimOutcome:
    return RouteClaimOutcome(
        claimed=ClaimedRoute(
            chunk_id=chunk_id,
            runner_id=runner_id,
            workspace_id="ws1",
            environment_ids=["e1"],
            envelope=envelope,
            route_token=route_token,
        )
    )


def no_retry_clock() -> ManualMonotonicClock:
    """A ``HubProxy`` retry clock whose sleeps advance its own reading instead of waiting —
    every component test wiring a hub double that can answer with a retryable failure
    injects one via ``create_app``'s ``hub_retry_clock`` instead of riding the real clock."""
    return ManualMonotonicClock()


@contextmanager
def loop_graph(
    config: RunnerConfig, *, events: EventBroker | None = None, runner_id: str | None = None
) -> Generator[StandaloneRunner, None, None]:
    """The composition root's process graph over ``config``, closed on exit — the one owner
    of a graph for every test that builds a :class:`LoopContext` or a ``PeriodicDriver``. Its runner is bound to
    ``runner_id``, else to the id ``config`` carries, else to the fixture runner."""
    built = BuiltRunner(runner_id or config.runner_id or FIXTURE_RUNNER_ID, config)
    graph = build_runner_process(HostConfig(root=config.root, db_url=config.db_url), built, events=events)
    try:
        yield graph
    finally:
        graph.close()


@contextmanager
def loop_context(
    config: RunnerConfig,
    *,
    broker: EventBroker | None = None,
    runner_prompt: str = "",
) -> Generator[LoopContext, None, None]:
    """A :class:`LoopContext` built by the loop-context factory over its own graph, closed on exit."""
    with loop_graph(config, events=broker) as graph:
        ctx = loop_context_of(graph, config, FakeHub(), runner_prompt=runner_prompt)
        yield ctx


class FakeHarnessHealth:
    """An :class:`IReadHarnessHealth` over a scripted per-harness table — for API and dashboard
    tests that need a served health read without a real cache."""

    def __init__(
        self,
        results: dict[str, HarnessHealthResult] | None = None,
        *,
        versions: dict[str, str] | None = None,
        ranges: dict[str, str] | None = None,
    ) -> None:
        self._results = results or {}
        self._versions = versions or {}
        self._ranges = ranges or {}

    def get(self, harness_id: str) -> HarnessHealthResult | None:
        return self._results.get(harness_id)

    def displayed_version(self, harness_id: str) -> str | None:
        return self._versions.get(harness_id)

    def admitted_range(self, harness_id: str) -> str | None:
        return self._ranges.get(harness_id)
