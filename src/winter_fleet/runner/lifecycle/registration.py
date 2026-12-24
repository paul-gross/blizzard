"""The registration step — register at the hub, record the identity and served projects its reply names, seed the
runner's settings, and mirror the hub's pause brake.

The hub resolves who this runner is from its bearer token, and a registration never adopts an id: a reply naming
another runner writes nothing and turns the verdict to a mismatch. A failed registration leaves what stood, and a
refused version halts the runner alone until an admitted registration lifts it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid
from winter_fleet.runner.environments.workspaces import IWorkspaceHomes, IWorkspaceProviders
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.client import (
    BindingDeclaration,
    DecliningDeclaration,
    HubClientError,
    IHubClient,
    RunnerVersionRefused,
    SubscriptionDeclaration,
)
from winter_fleet.runner.hub.hub_version import HubVersionHolder
from winter_fleet.runner.hub.identity import (
    ICurrentRunnerIdentity,
    IdentityVerdictHolder,
    IRunnerIdentityStore,
    RunnerIdentity,
    RunnerIdentityHolder,
    answered_tenant,
    judged,
)
from winter_fleet.runner.hub.mark_reports import MarkReports
from winter_fleet.runner.hub.served_projects import IWriteServedProjectsRepository
from winter_fleet.runner.lifecycle.identity_check import log_transition
from winter_fleet.runner.lifecycle.shell_runs import ShellRunContext
from winter_fleet.runner.marks.model import MarkSetting
from winter_fleet.runner.process.check_supervisor import ICheckSupervision
from winter_fleet.runner.throttle.gate import GateConfig, GateContext, GateStores, GateSubscription, ThrottleGate
from winter_fleet.runner.throttle.pause import IWritePauseRepository, RunnerBrakes
from winter_fleet.runner.throttle.report import declining_report
from winter_fleet.runner.transactions import IRunnerTransactions

_log = get_logger("winter_fleet.runner.loop")


def shell_capable(
    workspaces: IWorkspaceProviders, workspace_ids: Sequence[str], supervision: ICheckSupervision
) -> bool:
    """A runner-wide promise must hold for every binding, not just its home."""
    if not workspace_ids:
        return False
    for workspace_id in set(workspace_ids):
        provider = workspaces.provider(workspace_id)
        if provider is None or provider.check_profile() is None:
            return False
    return supervision.supported()


def registered_runner_id(identity: ICurrentRunnerIdentity) -> str | None:
    """This runner's hub-minted id, or ``None`` before its first successful registration — when
    nothing may be claimed and no route may be judged ours or another runner's."""
    current = identity.current()
    return current.runner_id if current is not None else None


class DeclaredSubscription(GateSubscription, Protocol):
    """One subscription the registration declares to the hub."""

    @property
    def slug(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def provider(self) -> str: ...


class RegistrationStores(GateStores, Protocol):
    @property
    def identity(self) -> IRunnerIdentityStore: ...
    @property
    def served_projects(self) -> IWriteServedProjectsRepository: ...
    @property
    def pause(self) -> IWritePauseRepository: ...
    @property
    def transactions(self) -> IRunnerTransactions: ...


class ISeedRunnerSettings(Protocol):
    def run(self) -> None:
        """Seed the bound runner's record from its file entry, never overwriting a held entry. Raises
        :class:`SettingsInvalid` or ``ValueError`` on a refusal, writing nothing."""
        ...


class RegistrationConfig(GateConfig, Protocol):
    @property
    def runner_id(self) -> str: ...
    @property
    def runner_name(self) -> str: ...
    @property
    def bound_workspace_ids(self) -> tuple[str, ...]: ...
    @property
    def public_url(self) -> str: ...
    @property
    def redirect_uris(self) -> tuple[str, ...]: ...
    @property
    def gates(self) -> tuple[str, ...]: ...
    @property
    def projects(self) -> tuple[str, ...] | None: ...
    @property
    def bindings(self) -> tuple[BindingDeclaration, ...] | None: ...
    @property
    def agents(self) -> int: ...
    @property
    def subscription(self) -> str | None: ...
    @property
    def declares_subscriptions(self) -> bool: ...
    @property
    def mark(self) -> MarkSetting: ...


class RegistrationContext(GateContext, ShellRunContext, Protocol):
    """What the registration step reads and writes — and the throttle gate's readings, from which it reports why the
    runner is declining."""

    @property
    def stores(self) -> RegistrationStores: ...
    @property
    def clock(self) -> IClock: ...
    @property
    def hub(self) -> IHubClient: ...
    @property
    def identity(self) -> RunnerIdentityHolder: ...
    @property
    def identity_verdict(self) -> IdentityVerdictHolder: ...
    @property
    def hub_version(self) -> HubVersionHolder: ...
    @property
    def config(self) -> RegistrationConfig: ...
    @property
    def subscriptions(self) -> Sequence[DeclaredSubscription]: ...
    @property
    def workspaces(self) -> IWorkspaceHomes: ...
    @property
    def marks(self) -> MarkReports: ...
    @property
    def settings_seed(self) -> ISeedRunnerSettings | None:
        """The seed of this runner's settings record — ``None`` for a runner composed over no file entry."""
        ...

    def capability_snapshot(self) -> tuple[HarnessCapability, ...]: ...


@dataclass(frozen=True)
class Registration:
    """Register (doubling as the runner-level liveness heartbeat), record the identity the reply
    names, mirror the hub's pause brake locally, then send the mark's icon if the reply asks for it."""

    ctx: RegistrationContext

    def run(self) -> None:
        ctx = self.ctx
        workspace_id = ctx.workspaces.home(ctx.config.bound_workspace_ids)
        provider = ctx.workspaces.provider(workspace_id)
        pause = ctx.stores.pause
        declining = declining_report(
            ThrottleGate(ctx).claims(RunnerBrakes(local=pause.local_paused(), hub=pause.hub_paused())),
            now=ctx.clock.now(),
        )
        mark = ctx.marks.declared(ctx.config.runner_id, ctx.config.mark)
        try:
            reply = ctx.hub.register_runner(
                ctx.config.runner_name,
                workspace_id,
                env_capacity=provider.capacity() if provider is not None else None,
                url=ctx.config.public_url or None,
                redirect_uris=ctx.config.redirect_uris,
                capabilities=ctx.capability_snapshot(),
                shell_checks=shell_capable(
                    ctx.workspaces, ctx.config.bound_workspace_ids or (workspace_id,), ctx.shell_runs.supervision
                ),
                # A registered host reports the roster itself, so its runners send none.
                subscriptions=(
                    tuple(
                        SubscriptionDeclaration(slug=s.slug, name=s.name, provider=s.provider)
                        for s in ctx.subscriptions
                    )
                    if ctx.config.declares_subscriptions
                    else None
                ),
                gates=ctx.config.gates,
                projects=ctx.config.projects,
                bindings=ctx.config.bindings,
                agents=ctx.config.agents or None,
                subscription=ctx.config.subscription,
                declining=tuple(DecliningDeclaration(d.lever, d.detail, d.subscription, d.until) for d in declining),
                mark=mark,
            )
        except RunnerVersionRefused as refused:
            was = ctx.identity_verdict.refuse_version(refused.refusal.detail)
            log_transition(ctx.identity_verdict, was)
            return
        except HubClientError:
            return  # hub unreachable — the last identity and the last-mirrored brake hold
        ctx.hub_version.hold(reply)
        if ctx.identity_verdict.version_refused():
            was = ctx.identity_verdict.admit_version()
            log_transition(ctx.identity_verdict, was)
        now = ctx.clock.now()
        stored = ctx.stores.identity.runner_identity()
        state = judged(ctx.config.runner_id, reply.runner_id)
        if state is IdentityState.MISMATCHED:
            was = ctx.identity_verdict.record(
                state,
                store_runner_id=ctx.config.runner_id,
                token_runner_id=reply.runner_id,
                checked_at=now,
            )
            log_transition(ctx.identity_verdict, was)
            return  # the reply names another runner: its brake is not this runner's
        tenant_id, tenant_name = answered_tenant(stored, reply.tenant_id, reply.tenant_name)
        identity = RunnerIdentity(
            runner_id=reply.runner_id,
            runner_name=reply.runner_name,
            registered_at=now,
            tenant_id=tenant_id,
            tenant_name=tenant_name,
        )
        # The row first, then the holder: a crash between them leaves the holder to be rebuilt from the row.
        ctx.stores.identity.record_runner_identity(identity)
        ctx.identity.hold(identity)
        if reply.projects is not None:
            # The answer's rows and the identity row's marker commit together, or neither does.
            with ctx.stores.transactions.begin() as unit:
                ctx.stores.served_projects.record_served_projects(reply.projects, at=now, transaction=unit)
                ctx.stores.identity.record_projects_answered(now, transaction=unit)
        if stored is None or (stored.runner_name, stored.tenant_name) != (identity.runner_name, identity.tenant_name):
            _log.info(
                "runner identity recorded",
                runner_id=identity.runner_id,
                runner_name=identity.runner_name,
                tenant_id=identity.tenant_id,
                tenant_name=identity.tenant_name,
                was_runner_name=stored.runner_name if stored is not None else None,
            )
        if not ctx.identity_verdict.matched():
            was = ctx.identity_verdict.record(
                state,
                store_runner_id=identity.runner_id,
                token_runner_id=reply.runner_id,
                checked_at=now,
            )
            log_transition(ctx.identity_verdict, was)
        self._seed_settings()
        self._mirror_brake(reply.runner_id)
        # Last, so a slow upload delays nothing the tick reads.
        ctx.marks.runner_answered(reply.runner_id, mark, wanted=reply.mark_icon_wanted, hub=ctx.hub)

    def _mirror_brake(self, runner_id: str) -> None:
        ctx = self.ctx
        try:
            paused = ctx.hub.fetch_runner_paused(runner_id)
        except HubClientError:
            return  # keep the last-mirrored brake
        ctx.stores.pause.set_hub_paused(paused=paused, at=ctx.clock.now())

    def _seed_settings(self) -> None:
        seed = self.ctx.settings_seed
        if seed is None:
            return
        try:
            seed.run()
        except (SettingsInvalid, ValueError) as exc:
            _log.warning("runner settings seed refused", runner_id=self.ctx.config.runner_id, detail=str(exc))
