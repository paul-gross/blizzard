"""The host's records as a running host serves them: its workspace registry and subscription passes, the tick's
reconcile of both against the records, the record services, and the report built over what is in force."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.config import HostWorkspace, RunnerConfig, SubscriptionDeclaration
from winter_fleet.runner.environments.factory import WorkspaceLaunch, build_workspace_provider
from winter_fleet.runner.environments.workspaces import (
    HostWorkspaces,
    IWorkspaceEntries,
    WorkspaceEntry,
    WorkspaceLocks,
    WorkspaceRegistry,
)
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_records.model import HostRecordsSnapshot
from winter_fleet.runner.host_records.ports import IWriteHostSubscriptionRecords, IWriteHostWorkspaceRecords
from winter_fleet.runner.host_records.service import (
    HostRecordService,
    HostRecordServices,
    SubscriptionRecordService,
    WorkspaceRecordService,
)
from winter_fleet.runner.host_settings_reader import (
    HostRecordValidation,
    HostSettingsInForce,
    HostSettingsReader,
    HostSettingsSnapshot,
)
from winter_fleet.runner.hub.client import HostReport, HostReportedWorkspace, IHostReportSource
from winter_fleet.runner.hub.client import SubscriptionDeclaration as HubSubscriptionDeclaration
from winter_fleet.runner.hub.host_registration import ICurrentHostRegistration
from winter_fleet.runner.hub.mark_reports import HOST_OWNER, MarkReports
from winter_fleet.runner.loop.host_tick import HostTick, HostTickInForce
from winter_fleet.runner.marks.model import DeclaredMark, MarkSetting
from winter_fleet.runner.process.child_env import ToolProfileHolder
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.stores import IRunnerAudit
from winter_fleet.runner.subscriptions.bindings import ISubscriptionBindings
from winter_fleet.runner.throttle.floor import FloorTiming
from winter_fleet.runner.throttle.resample import FloorResampleTriggers
from winter_fleet.runner.throttle.usage_limits import IWriteSubscriptionUsageLimitRepository
from winter_fleet.runner.transactions import IHostTransactions
from winter_fleet.runner.usage.credential_renewal import CredentialRenewalPass, RenewableSubscription
from winter_fleet.runner.usage.external_usage_sample import (
    ExternalUsageAttemptLane,
    ExternalUsageSamplePass,
    IAttemptLaneRoster,
    IAttemptLaneRunner,
    IRunnerAttemptRecords,
    IRunnerEventPublishers,
    SampledSubscription,
)
from winter_fleet.runner.usage.repository import (
    IWriteExternalUsageRepository,
    IWriteHostLaneAppendRepository,
    IWriteHostLaneRepository,
)


def pool_held_ids(audit: IRunnerAudit, workspace_id: str) -> Callable[[], list[str]]:
    """The environment ids any of the host's runners holds in ``workspace_id``'s pool, or under no workspace."""

    def held() -> list[str]:
        return list(dict.fromkeys(b.environment_id for b in audit.held_workspace_bindings(workspace_id)))

    return held


def build_workspaces(
    declared: Sequence[HostWorkspace],
    host_root: Path,
    *,
    launch: WorkspaceLaunch,
    audit: IRunnerAudit | None = None,
    locks: WorkspaceLocks | None = None,
    revisions: Mapping[str, int] | None = None,
    keep: WorkspaceRegistry | None = None,
    retired: Sequence[HostWorkspace] = (),
) -> WorkspaceRegistry:
    """The host's workspace registry over ``locks``: one provider per declared workspace, launching through
    ``launch``, its spawn root and standing prompt resolved now — an unresolvable prompt raises. With ``audit``, each
    provider reads its pool's held set host-wide. A workspace ``keep`` holds at its ``revisions`` entry keeps its
    provider; ``retired`` ones serve only what they hold."""
    revisions = revisions or {}

    def entry(workspace: HostWorkspace) -> WorkspaceEntry:
        revision = revisions.get(workspace.id)
        kept = keep.entry(workspace.id) if keep is not None else None
        if kept is not None and revision is not None and kept.revision == revision:
            return kept
        held_ids = pool_held_ids(audit, workspace.id) if audit is not None else None
        provider = build_workspace_provider(workspace.settings(host_root), launch=launch, held_ids=held_ids)
        return WorkspaceEntry(
            workspace.id,
            provider,
            spawn_root=provider.spawn_root(),
            prompt=workspace.resolved_prompt(host_root),
            max_environments=workspace.max_environments,
            revision=revision,
        )

    return WorkspaceRegistry(
        [entry(workspace) for workspace in declared],
        retired=[entry(workspace) for workspace in retired],
        locks=locks,
    )


def host_workspaces(
    config: RunnerConfig, children: IChildProcesses, tool_profile: ToolProfileHolder, audit: IRunnerAudit
) -> HostWorkspaces:
    """The holder of the host's workspaces, first filled with the ones ``config`` declares."""
    launch = WorkspaceLaunch(children=children, env=tool_profile)
    return HostWorkspaces(build_workspaces(config.workspaces, config.root, launch=launch, audit=audit))


def renewable_subscription(
    declaration: SubscriptionDeclaration, bindings: ISubscriptionBindings
) -> RenewableSubscription | None:
    """``declaration`` with its provider's renewer binding; ``None`` when its provider binds none."""
    renewer = bindings.renewer(declaration)
    if renewer is None:
        return None
    return RenewableSubscription(
        slug=declaration.slug, sample_interval_seconds=declaration.sample_interval_seconds, renewer=renewer
    )


def credential_renewal_pass(
    declarations: Sequence[SubscriptionDeclaration],
    renewals: IWriteExternalUsageRepository,
    clock: IClock,
    *,
    bindings: ISubscriptionBindings,
) -> CredentialRenewalPass | None:
    """Every subscription the host declares paired with its provider's renewer binding; ``None`` when no provider
    binds one."""
    renewable = [
        renewable
        for declaration in declarations
        if (renewable := renewable_subscription(declaration, bindings)) is not None
    ]
    return renewal_pass(renewable, renewals, clock)


def renewal_pass(
    renewable: Sequence[RenewableSubscription], renewals: IWriteExternalUsageRepository, clock: IClock
) -> CredentialRenewalPass | None:
    if not renewable:
        return None
    return CredentialRenewalPass(subscriptions=renewable, renewals=renewals, clock=clock)


def sampled_subscription(declaration: SubscriptionDeclaration, bindings: ISubscriptionBindings) -> SampledSubscription:
    """``declaration`` with its provider's sampler."""
    return SampledSubscription(
        slug=declaration.slug,
        name=declaration.name,
        sample_interval_seconds=declaration.sample_interval_seconds,
        sampler=bindings.sampler(declaration),
        unconfirmed_grace_seconds=declaration.unconfirmed_grace_seconds,
        assumed_reset_seconds=declaration.assumed_reset_seconds,
    )


def external_usage_sample_pass(
    declarations: Sequence[SubscriptionDeclaration],
    *,
    bindings: ISubscriptionBindings,
    attempts: IWriteExternalUsageRepository,
    usage_limits: IWriteSubscriptionUsageLimitRepository,
    host_lane: IWriteHostLaneAppendRepository,
    clock: IClock,
    runners: Callable[[], Sequence[IAttemptLaneRunner]],
    runner_attempts: IRunnerAttemptRecords,
    runner_events: IRunnerEventPublishers,
    registration: ICurrentHostRegistration,
    transactions: IHostTransactions,
) -> ExternalUsageSamplePass | None:
    """Every subscription the host declares paired with its provider's sampler; ``None`` when the host declares
    none. ``registration`` says whether the host holds a host token, so its attempts ride its own lane."""
    return sample_pass(
        [sampled_subscription(declaration, bindings) for declaration in declarations],
        attempts=attempts,
        usage_limits=usage_limits,
        host_lane=host_lane,
        clock=clock,
        runners=runners,
        runner_attempts=runner_attempts,
        runner_events=runner_events,
        registration=registration,
        transactions=transactions,
    )


def sample_pass(
    sampled: Sequence[SampledSubscription],
    *,
    attempts: IWriteExternalUsageRepository,
    usage_limits: IWriteSubscriptionUsageLimitRepository,
    host_lane: IWriteHostLaneAppendRepository,
    clock: IClock,
    runners: Callable[[], Sequence[IAttemptLaneRunner]],
    runner_attempts: IRunnerAttemptRecords,
    runner_events: IRunnerEventPublishers,
    registration: ICurrentHostRegistration,
    transactions: IHostTransactions,
) -> ExternalUsageSamplePass | None:
    if not sampled:
        return None
    return ExternalUsageSamplePass(
        subscriptions=sampled,
        attempts=attempts,
        early=FloorResampleTriggers(
            usage_limits, attempts, {subscription.slug: FloorTiming.of(subscription) for subscription in sampled}
        ),
        sink=ExternalUsageAttemptLane(
            host_lane,
            runners,
            samples=attempts,
            transactions=transactions,
            attempts=runner_attempts,
            events=runner_events,
            registration=registration,
        ),
        clock=clock,
    )


class HostRecordsReconcile:
    """The host tick's reconcile of its workspaces and subscriptions against the pass's snapshot of their records:
    a moved workspace record rebuilds the registry in one assignment, unmoved workspaces keeping their providers; a
    moved subscription rebuilds its sampler and renewer. A rebuild that raises keeps what is in force, and the next
    pass tries again."""

    def __init__(
        self,
        host: HostConfig,
        reader: HostSettingsReader,
        workspaces: HostWorkspaces,
        tick_in_force: HostTickInForce[SubscriptionDeclaration],
        bindings: ISubscriptionBindings,
        children: IChildProcesses,
        tool_profile: ToolProfileHolder,
        clock: IClock,
        registration: ICurrentHostRegistration,
        roster: IAttemptLaneRoster,
        runner_attempts: IRunnerAttemptRecords,
        runner_events: IRunnerEventPublishers,
        audit: IRunnerAudit,
        external_usage: IWriteExternalUsageRepository,
        host_lane: IWriteHostLaneRepository,
        usage_limits: IWriteSubscriptionUsageLimitRepository,
        transactions: IHostTransactions,
    ) -> None:
        self._root = host.root
        self._reader = reader
        self._workspaces = workspaces
        self._tick_in_force = tick_in_force
        self._bindings = bindings
        self._children = children
        self._tool_profile = tool_profile
        self._clock = clock
        self._registration = registration
        self._roster = roster
        self._runner_attempts = runner_attempts
        self._runner_events = runner_events
        self._audit = audit
        self._external_usage = external_usage
        self._host_lane = host_lane
        self._usage_limits = usage_limits
        self._transactions = transactions
        self._log = get_logger("winter_fleet.runner.loop")
        self._workspaces_at: tuple[tuple[str, int], ...] | None = None
        self._subscriptions_at: dict[str, int] | None = None
        self._sampled: dict[str, SampledSubscription] = {}
        self._renewable: dict[str, RenewableSubscription | None] = {}

    def fill(self, workspaces: Sequence[HostWorkspace], subscriptions: Sequence[SubscriptionDeclaration]) -> None:
        """Fill the holders first with ``workspaces``, none retired, and the passes of ``subscriptions`` alone, for a
        host composed before its records were seeded. Unlike :meth:`run`, which keeps the last good registry, a
        workspace or subscription that will not build raises, since nothing good is in force yet."""
        registry = build_workspaces(
            workspaces,
            self._root,
            launch=WorkspaceLaunch(children=self._children, env=self._tool_profile),
            audit=self._audit,
            locks=self._workspaces.locks,
        )
        sampled = [sampled_subscription(declaration, self._bindings) for declaration in subscriptions]
        renewable = [renewable_subscription(declaration, self._bindings) for declaration in subscriptions]
        tick, _ = self._tick_in_force.snapshot()
        self._workspaces.set(registry)
        self._tick_in_force.hold(self._with_passes(tick, sampled, renewable), tuple(subscriptions))

    def run(self, effective: HostConfig, snapshot: HostSettingsSnapshot) -> None:
        records = snapshot.records
        if records is None:
            return
        try:
            self._reconcile_workspaces(effective, snapshot, records)
        except Exception:  # a prompt file gone, a provider that will not build: keep the registry in force
            self._log.warning("workspace rebuild failed — the host keeps its workspaces", exc_info=True)
        try:
            self._reconcile_subscriptions(effective, records)
        except Exception:
            self._log.warning("subscription rebuild failed — the host keeps its subscriptions", exc_info=True)

    def _reconcile_workspaces(
        self, effective: HostConfig, snapshot: HostSettingsSnapshot, records: HostRecordsSnapshot
    ) -> None:
        at = tuple((record.key, record.revision) for record in (*records.workspaces, *records.retired_workspaces))
        if at == self._workspaces_at:
            return
        current = self._workspaces.current()
        registry = build_workspaces(
            effective.workspaces,
            self._root,
            launch=WorkspaceLaunch(children=self._children, env=self._tool_profile),
            audit=self._audit,
            locks=self._workspaces.locks,
            revisions=dict(at),
            # The registry the host was composed with carries no record revisions, so the first pass builds each anew.
            keep=current if self._workspaces_at is not None else None,
            retired=self._reader.retired_workspaces(snapshot),
        )
        self._workspaces.set(registry)
        if self._workspaces_at is not None:
            self._log.info("host workspaces rebuilt", workspaces=list(registry.ids()))
        self._workspaces_at = at

    def _reconcile_subscriptions(self, effective: HostConfig, records: HostRecordsSnapshot) -> None:
        at = {record.key: record.revision for record in records.subscriptions}
        if at == self._subscriptions_at:
            return
        declared = {declaration.slug: declaration for declaration in effective.subscriptions}
        sampled: dict[str, SampledSubscription] = {}
        renewable: dict[str, RenewableSubscription | None] = {}
        for slug, declaration in declared.items():
            if (
                slug in self._sampled
                and self._subscriptions_at is not None
                and self._subscriptions_at.get(slug) == at.get(slug)
            ):
                sampled[slug], renewable[slug] = self._sampled[slug], self._renewable.get(slug)
                continue
            sampled[slug] = sampled_subscription(declaration, self._bindings)
            renewable[slug] = renewable_subscription(declaration, self._bindings)
        first = self._subscriptions_at is None
        old_tick, old_subscriptions = self._tick_in_force.snapshot()
        if first and tuple(declared) == tuple(s.slug for s in old_subscriptions):
            # The pass the host was composed with already serves these declarations.
            self._sampled, self._renewable, self._subscriptions_at = sampled, renewable, at
            return
        tick = self._with_passes(old_tick, tuple(sampled.values()), tuple(renewable.values()))
        self._tick_in_force.hold(tick, tuple(declared.values()))
        self._sampled, self._renewable, self._subscriptions_at = sampled, renewable, at
        self._log.info("host subscriptions rebuilt", subscriptions=list(declared))

    def _with_passes(
        self,
        tick: HostTick,
        sampled: Sequence[SampledSubscription],
        renewable: Sequence[RenewableSubscription | None],
    ) -> HostTick:
        """``tick`` with its sample and renewal passes built over ``sampled`` and each renewable one."""
        return replace(
            tick,
            external_usage_sample=sample_pass(
                tuple(sampled),
                attempts=self._external_usage,
                usage_limits=self._usage_limits,
                host_lane=self._host_lane,
                clock=self._clock,
                runners=self._roster.current,
                runner_attempts=self._runner_attempts,
                runner_events=self._runner_events,
                registration=self._registration,
                transactions=self._transactions,
            ),
            credential_renewal=renewal_pass(
                tuple(held for held in renewable if held is not None), self._external_usage, self._clock
            ),
        )


def host_records_reconcile(
    host: HostConfig,
    reader: HostSettingsReader,
    workspaces: HostWorkspaces,
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    bindings: ISubscriptionBindings,
    children: IChildProcesses,
    tool_profile: ToolProfileHolder,
    clock: IClock,
    registration: ICurrentHostRegistration,
    roster: IAttemptLaneRoster,
    runner_attempts: IRunnerAttemptRecords,
    runner_events: IRunnerEventPublishers,
    audit: IRunnerAudit,
    external_usage: IWriteExternalUsageRepository,
    host_lane: IWriteHostLaneRepository,
    usage_limits: IWriteSubscriptionUsageLimitRepository,
    transactions: IHostTransactions,
) -> HostRecordsReconcile:
    return HostRecordsReconcile(
        host,
        reader,
        workspaces,
        tick_in_force,
        bindings,
        children,
        tool_profile,
        clock,
        registration,
        roster,
        runner_attempts,
        runner_events,
        audit,
        external_usage,
        host_lane,
        usage_limits,
        transactions,
    )


def workspace_record_service(
    reader: HostSettingsReader,
    records: IWriteHostWorkspaceRecords,
    clock: IClock,
    transactions: IHostTransactions,
) -> WorkspaceRecordService:
    """The workspace kind's service over its records, judging a write by ``reader``'s host file parse beside the host's
    stored entries and records."""
    return WorkspaceRecordService(
        HostRecordService(RecordKind.WORKSPACE, records, HostRecordValidation(reader), clock, transactions)
    )


def subscription_record_service(
    reader: HostSettingsReader,
    records: IWriteHostSubscriptionRecords,
    clock: IClock,
    transactions: IHostTransactions,
) -> SubscriptionRecordService:
    """The subscription kind's service over its records, judging a write as the workspace kind's does."""
    return SubscriptionRecordService(
        HostRecordService(RecordKind.SUBSCRIPTION, records, HostRecordValidation(reader), clock, transactions)
    )


def host_record_services(
    workspaces: WorkspaceRecordService, subscriptions: SubscriptionRecordService
) -> HostRecordServices:
    """Both kinds' services by kind, for a caller that learns the kind only at run time."""
    return HostRecordServices(
        {RecordKind.WORKSPACE: workspaces.service, RecordKind.SUBSCRIPTION: subscriptions.service}
    )


def host_report(
    config: RunnerConfig,
    workspaces: IWorkspaceEntries,
    subscriptions: Sequence[SubscriptionDeclaration],
    mark: DeclaredMark | None,
) -> HostReport:
    """What the host reports about itself: every public URL in declaration order, the panel's sign-in callback URIs,
    each workspace it serves with the environments it holds, and the subscriptions it serves — a retired one of
    either never among them — and ``mark``."""
    reported = [
        HostReportedWorkspace(
            workspace_id=entry.workspace_id,
            env_capacity=entry.provider.capacity(),
            claim_limit=entry.provider.claim_limit(),
        )
        for entry in workspaces.entries()
    ]
    return HostReport(
        url=config.public_url or None,
        redirect_uris=config.redirect_uris,
        urls=config.public_origins.urls,
        workspaces=tuple(reported),
        subscriptions=tuple(
            HubSubscriptionDeclaration(slug=declared.slug, name=declared.name, provider=declared.provider)
            for declared in subscriptions
        ),
        mark=mark,
    )


class HostReportSource:
    """The host report over the workspaces, subscriptions and mark in force at each call: the mark as the host tick's
    pass took it, or as the host's record stands before the first pass and on a host that takes none."""

    def __init__(
        self,
        config: RunnerConfig,
        workspaces: HostWorkspaces,
        tick_in_force: HostTickInForce[SubscriptionDeclaration],
        in_force: HostSettingsInForce | None,
        reader: HostSettingsReader,
        marks: MarkReports,
    ) -> None:
        self._config = config
        self._workspaces = workspaces
        self._tick_in_force = tick_in_force
        self._in_force = in_force
        self._recorded_mark = reader.live(lambda host: host.mark)
        self._marks = marks

    def report(self) -> HostReport:
        mark = self._marks.declared(HOST_OWNER, self._mark())
        return host_report(self._config, self._workspaces, self._tick_in_force.subscriptions(), mark)

    def _mark(self) -> MarkSetting:
        effective = self._in_force.effective if self._in_force is not None else None
        return effective.mark if effective is not None else self._recorded_mark()


_conforms: type[IHostReportSource] = HostReportSource


def host_report_source(
    config: RunnerConfig,
    workspaces: HostWorkspaces,
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    in_force: HostSettingsInForce | None,
    reader: HostSettingsReader,
    marks: MarkReports,
) -> HostReportSource:
    return HostReportSource(config, workspaces, tick_in_force, in_force, reader, marks)
