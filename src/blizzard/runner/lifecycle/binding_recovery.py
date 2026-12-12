"""Recover dormant leases whose local tenure disagrees with the hub route."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from typing import Literal, Protocol

from blizzard.foundation.chunk_status import TERMINAL_STATUSES, ChunkStatus
from blizzard.foundation.clock import IClock
from blizzard.foundation.crash import crashpoint
from blizzard.foundation.ids import Id
from blizzard.foundation.leases import LeaseClosureReason
from blizzard.runner.environments.recovery import BindingRecovery, BindingRelease, IWriteBindingRecoveryRepository
from blizzard.runner.environments.repository import (
    EnvBinding,
    HostEnvBinding,
    IdentifiedBinding,
    IReadEnvironmentRepository,
    IWriteEnvironmentRepository,
    group_bindings_by_chunk,
)
from blizzard.runner.environments.workspaces import IWorkspaceAcquisition
from blizzard.runner.hub.chunk_status_cache import IChunkViews, MissingChunkCursor
from blizzard.runner.hub.client import HubClientError, IBindingRecoveryHub, IHubClient
from blizzard.runner.hub.identity import ICurrentRunnerIdentity
from blizzard.runner.leases.model import Lease
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.lifecycle.attempt import Attempt, AttemptContext
from blizzard.runner.lifecycle.env_release import EnvironmentRelease
from blizzard.runner.lifecycle.registration import registered_runner_id
from blizzard.runner.lifecycle.shell_recovery import recovery_owns
from blizzard.runner.lifecycle.shell_runs import cancel_shell
from blizzard.runner.lifecycle.spawn import SpawnHostStores, SpawnStores
from blizzard.runner.lifecycle.takeover import IWriteTakeoverRepository
from blizzard.runner.node_steps.chunk_state import ChunkState
from blizzard.runner.process.probe import IProcessProbe
from blizzard.runner.throttle.release import ReleaseReason, ReleaseRefusals, between_steps_release_accepted

_ATTEMPT_ID_PREFIX = "br"
_CP_INTENT = crashpoint("binding-recovery.after-intent", "recovery intent durable; route still held")
_CP_RELEASE = crashpoint("binding-recovery.after-hub-release", "hub released route; local cleanup pending")
_CP_FIRST_BINDING = crashpoint(
    "binding-recovery.after-first-binding-release", "one of several bindings released; the rest still held"
)
_CP_CLEANUP = crashpoint("binding-recovery.after-binding-release", "bindings released; lease closure pending")
_CP_RELEASE_INTENT = crashpoint("release.binding-intent.before-hub", "lease-less release intent is durable")
_CP_RELEASE_BINDING = crashpoint("release.binding-after-release", "a lease-less binding is released; intent remains")


def _replacement_handoff(
    view: ChunkState, item: BindingRecovery | BindingRelease, runner_id: str, bindings: list[EnvBinding]
) -> bool:
    return (
        view.status == ChunkStatus.RUNNING
        and view.route_runner_id == runner_id
        and view.route_id is not None
        and view.route_id != item.route_id
        and view.pause is None
        and view.decision is None
        and view.route_workspace_id is not None
        and view.route_environment_ids is not None
        and bool(bindings)
        and all(binding.workspace_id == view.route_workspace_id for binding in bindings)
        and {binding.environment_id for binding in bindings} == set(view.route_environment_ids)
        and len(bindings) == len(view.route_environment_ids)
    )


def _replacement_mismatch_handoff(
    view: ChunkState, item: BindingRelease, runner_id: str, bindings: list[EnvBinding]
) -> bool:
    if (
        view.status != ChunkStatus.RUNNING
        or view.route_runner_id != runner_id
        or view.route_id is None
        or view.route_id == item.route_id
        or view.pause is not None
        or view.decision is not None
        or view.route_workspace_id is None
        or view.route_environment_ids is None
        or not bindings
        or any(binding.workspace_id != view.route_workspace_id for binding in bindings)
    ):
        return False
    local = {binding.environment_id for binding in bindings}
    route = set(view.route_environment_ids)
    return (
        len(local) == len(bindings)
        and len(route) == len(view.route_environment_ids)
        and bool(local & route)
        and local != route
    )


def _old_tenure_ended(
    view: ChunkState, item: BindingRecovery | BindingRelease, runner_id: str, bindings: list[EnvBinding]
) -> bool:
    if view.status in TERMINAL_STATUSES:
        return view.route_id in (None, item.route_id) and view.route_runner_id in (None, runner_id)
    if view.route_id is None and view.route_runner_id is None:
        return view.status == ChunkStatus.READY or (
            isinstance(item, BindingRelease)
            and item.kind == "incomplete-binding"
            and view.status == ChunkStatus.NEEDS_HUMAN
            and view.decision is None
            and view.pause is None
        )
    if view.route_id is None or view.route_id == item.route_id or view.route_runner_id is None:
        return False
    if view.route_runner_id == runner_id and _replacement_handoff(view, item, runner_id, bindings):
        return True
    return (
        view.route_workspace_id is not None
        and view.route_environment_ids is not None
        and all(
            binding.workspace_id is not None
            and (
                binding.workspace_id != view.route_workspace_id
                or binding.environment_id not in view.route_environment_ids
            )
            for binding in bindings
        )
    )


def _release(hub: IBindingRecoveryHub, item: BindingRecovery) -> bool:
    return hub.release_active_dormant(
        item.chunk_id,
        epoch=item.epoch,
        route_id=item.route_id,
        workspace_id=item.workspace_id,
        environment_ids=list(item.environment_ids),
    )


def _refused_route_still_held(hub: IHubClient, item: BindingRecovery | BindingRelease, runner_id: str) -> bool:
    view = hub.chunk_statuses([item.chunk_id]).get(item.chunk_id)
    return view is not None and view.route_id == item.route_id and view.route_runner_id == runner_id


class MismatchStores(Protocol):
    @property
    def environments(self) -> IReadEnvironmentRepository: ...
    @property
    def lease_record(self) -> IReadChunkLeaseRepository: ...


class MismatchContext(Protocol):
    @property
    def stores(self) -> MismatchStores: ...
    @property
    def identity(self) -> ICurrentRunnerIdentity: ...
    @property
    def chunk_views(self) -> IChunkViews: ...
    @property
    def hub(self) -> IHubClient: ...
    @property
    def missing_chunk_cursor(self) -> MissingChunkCursor: ...


def mismatched_active_chunks(ctx: MismatchContext) -> set[str]:
    """Hold known mismatches even when admission is deferred by live or human work."""
    runner_id = registered_runner_id(ctx.identity)
    if runner_id is None:
        return set()
    result: set[str] = set()
    bindings_by_chunk = group_bindings_by_chunk(ctx.stores.environments.held_bindings())
    leases = ctx.stores.lease_record.list_active_leases()
    try:
        views = ctx.hub.chunk_statuses([lease.chunk_id for lease in leases]) if leases else {}
    except HubClientError:
        return {lease.chunk_id for lease in leases if lease.pid is None}
    missing = [lease.chunk_id for lease in leases if lease.pid is None and lease.chunk_id not in views]
    selected = ctx.missing_chunk_cursor.next(missing)
    confirmed = None
    if selected is not None:
        try:
            if ctx.hub.chunk_definitively_missing(selected):
                confirmed = selected
        except HubClientError:
            pass
    for lease in leases:
        view = views.get(lease.chunk_id)
        if view is None:
            if lease.pid is None and lease.chunk_id != confirmed:
                result.add(lease.chunk_id)
            continue
        if (
            view.route_id is None
            and view.route_runner_id is None
            and (view.status == ChunkStatus.READY or view.status in TERMINAL_STATUSES)
        ):
            continue
        bindings = bindings_by_chunk.get(lease.chunk_id, [])
        # Ownership reconciliation may abandon the old lease only when no held
        # local environment can belong to the replacement route.
        if (
            view.route_runner_id is not None
            and view.route_runner_id != runner_id
            and view.route_id is not None
            and view.route_workspace_id is not None
            and view.route_environment_ids
            and all(
                binding.workspace_id is not None
                and (
                    binding.workspace_id != view.route_workspace_id
                    or binding.environment_id not in view.route_environment_ids
                )
                for binding in bindings
            )
        ):
            continue
        if (
            view.status != ChunkStatus.RUNNING
            or view.route_runner_id != runner_id
            or (lease.pid is None and view.route_id is None)
            or view.route_workspace_id is None
            or view.route_environment_ids is None
            or (lease.pid is None and (view.pause is not None or view.decision is not None))
        ):
            if lease.pid is None:
                result.add(lease.chunk_id)
            continue
        if (
            not view.route_environment_ids
            or len(bindings) != len(view.route_environment_ids)
            or set(view.route_environment_ids) != {row.environment_id for row in bindings}
            or any(row.workspace_id != view.route_workspace_id for row in bindings)
        ):
            result.add(lease.chunk_id)
    return result


class RecoveryStores(SpawnStores, Protocol):
    @property
    def binding_recovery(self) -> IWriteBindingRecoveryRepository: ...
    @property
    def environments(self) -> IWriteEnvironmentRepository: ...
    @property
    def takeover(self) -> IWriteTakeoverRepository: ...


class RecoveryAudit(Protocol):
    def held_workspace_bindings_with_runner(self, workspace_id: str) -> list[HostEnvBinding]: ...


class RecoveryHostStores(SpawnHostStores, Protocol):
    @property
    def runner_audit(self) -> RecoveryAudit: ...


class RecoveryContext(AttemptContext, Protocol):
    @property
    def stores(self) -> RecoveryStores: ...
    @property
    def host_stores(self) -> RecoveryHostStores: ...
    @property
    def workspaces(self) -> IWorkspaceAcquisition: ...
    @property
    def hub(self) -> IHubClient: ...
    @property
    def chunk_views(self) -> IChunkViews: ...
    @property
    def identity(self) -> ICurrentRunnerIdentity: ...
    @property
    def process(self) -> IProcessProbe: ...
    @property
    def clock(self) -> IClock: ...
    @property
    def env_release(self) -> EnvironmentRelease: ...
    @property
    def release_refusals(self) -> ReleaseRefusals: ...


@dataclass(frozen=True)
class BindingRecoverySweep:
    ctx: RecoveryContext

    def run(self) -> None:
        ctx = self.ctx
        runner_id = registered_runner_id(ctx.identity)
        if runner_id is None:
            return
        pending = {item.chunk_id: item for item in ctx.stores.binding_recovery.pending_binding_recoveries()}
        parked = ctx.stores.asks.parked_lease_ids()
        asks = {ask.lease_id for ask in ctx.stores.asks.open_asks()}
        submissions = ctx.stores.outbound.pending_submission_lease_ids()
        judges = ctx.stores.elicitations.in_flight_elicitations_by_lease()
        takeovers = ctx.stores.takeover.open_takeover_chunk_ids()
        escalations = ctx.stores.escalations.open_escalation_chunk_ids()
        leases = ctx.stores.lease_record.list_active_leases()
        shells = ctx.stores.lease_record.shell_attempts([lease.lease_id for lease in leases])
        eligible: list[Lease] = []
        for lease in leases:
            if (
                lease.chunk_id in pending
                or lease.lease_id in parked
                or lease.lease_id in asks
                or lease.lease_id in submissions
                or lease.lease_id in judges
                or lease.chunk_id in takeovers
                or lease.chunk_id in escalations
                or not self._dormant(lease)
            ):
                continue
            eligible.append(lease)
        identified = ctx.stores.environments.identified_held_bindings_for(lease.chunk_id for lease in eligible)
        try:
            views = ctx.hub.chunk_statuses([lease.chunk_id for lease in eligible]) if eligible else {}
        except HubClientError:
            views = {}
        for lease in eligible:
            item = self._candidate(lease, runner_id, identified.get(lease.chunk_id, ()), views.get(lease.chunk_id))
            if item is not None and lease.lease_id in shells:
                # A clean re-claim would erase the working changes the shell was selected to check.
                if shells[lease.lease_id].phase == "running" and recovery_owns(
                    ctx, lease, shells[lease.lease_id], retry=False
                ):
                    continue
                if cancel_shell(ctx, lease):
                    Attempt(ctx, lease, journal=shells[lease.lease_id]).quarantine_shell(
                        "Incomplete shell route binding"
                    )
                continue
            if item is not None and self._admit(item, lease):
                _CP_INTENT.reached()
                pending[item.chunk_id] = item
        for item in pending.values():
            self._replay(item, runner_id)
        for item in ctx.stores.binding_recovery.pending_binding_releases():
            self._replay_release(item, runner_id)

    def begin_release(
        self, chunk_id: str, view: ChunkState, *, kind: Literal["throttled", "incomplete-binding"]
    ) -> bool:
        """Capture a lease-less tenure before any route mutation; true means it must be held."""
        ctx = self.ctx
        runner_id = registered_runner_id(ctx.identity)
        if (
            runner_id is None
            or view.route_runner_id != runner_id
            or view.route_id is None
            or view.route_workspace_id is None
            or view.route_environment_ids is None
        ):
            return False
        if kind == "throttled" and ctx.release_refusals.refused(
            chunk_id, view.latest_epoch or 0, ReleaseReason.THROTTLED
        ):
            return True
        identified = ctx.stores.environments.identified_held_bindings(chunk_id)
        if not identified or any(row.binding.workspace_id is None for row in identified):
            return False
        item = BindingRelease(
            chunk_id=chunk_id,
            route_id=view.route_id,
            epoch=view.latest_epoch or 0,
            workspace_id=view.route_workspace_id,
            environment_ids=tuple(view.route_environment_ids),
            binding_ids=tuple(row.binding_id for row in identified),
            kind=kind,
            attempt_id=Id.mint(_ATTEMPT_ID_PREFIX, ctx.clock).value,
        )
        with ctx.stores.takeover.locked_takeover() as unit:
            if not ctx.stores.takeover.lease_less_release_allowed(
                chunk_id, unit=unit, allow_escalation_and_requeue=kind == "incomplete-binding"
            ):
                return True
            current = ctx.stores.environments.identified_held_bindings(chunk_id, unit=unit)
            if tuple(row.binding_id for row in current) != item.binding_ids:
                return True
            if not ctx.stores.binding_recovery.record_binding_release(item, recorded_at=ctx.clock.now(), unit=unit):
                return True
        _CP_RELEASE_INTENT.reached()
        self._replay_release(item, runner_id)
        return True

    def _replay_release(self, item: BindingRelease, runner_id: str) -> None:
        ctx = self.ctx
        active = ctx.stores.lease_record.active_lease_for_chunk(item.chunk_id)
        if item.chunk_id in ctx.stores.takeover.open_takeover_chunk_ids():
            return
        try:
            view = ctx.hub.chunk_statuses([item.chunk_id]).get(item.chunk_id)
            if view is None:
                if active is not None or not ctx.hub.chunk_definitively_missing(item.chunk_id):
                    return
                self._cleanup_release(item, runner_id)
                return
            identified = ctx.stores.environments.identified_held_bindings(item.chunk_id)
            bindings = [row.binding for row in identified]
            handoff = _replacement_handoff(view, item, runner_id, bindings)
            if active is not None and not handoff:
                return
            if not handoff and not {row.binding_id for row in identified}.issubset(item.binding_ids):
                return
            if (
                view.route_id == item.route_id
                and view.route_runner_id == runner_id
                and view.status not in TERMINAL_STATUSES
            ):
                if tuple(row.binding_id for row in identified) != item.binding_ids:
                    return
                if item.kind == "throttled":
                    if ctx.release_refusals.refused(item.chunk_id, item.epoch, ReleaseReason.THROTTLED):
                        return
                    token = ctx.stores.tokens.route_token(item.chunk_id)
                    if token is None:
                        return
                    accepted = ctx.hub.release_throttled(
                        item.chunk_id, epoch=item.epoch, route_id=item.route_id, route_token=token
                    )
                else:
                    token = ctx.hub.rekey_route_token_for_recovery(item.chunk_id, route_id=item.route_id)
                    ctx.stores.tokens.set_route_token(item.chunk_id, token=token, at=ctx.clock.now())
                    accepted = ctx.hub.release_incomplete_binding(
                        item.chunk_id,
                        epoch=item.epoch,
                        route_token=token,
                        route_id=item.route_id,
                        workspace_id=item.workspace_id,
                        environment_ids=list(item.environment_ids),
                        local_environment_ids=[row.binding.environment_id for row in identified],
                        local_workspace_ids=[row.binding.workspace_id for row in identified],
                    )
                if not accepted:
                    if not _refused_route_still_held(ctx.hub, item, runner_id):
                        return
                    if item.kind == "throttled":
                        ctx.release_refusals.remember(item.chunk_id, item.epoch, ReleaseReason.THROTTLED)
                    ctx.stores.binding_recovery.complete_binding_release(
                        chunk_id=item.chunk_id,
                        route_id=item.route_id,
                        epoch=item.epoch,
                        attempt_id=item.attempt_id,
                        completed_at=ctx.clock.now(),
                    )
                    return
                if item.kind == "throttled":
                    ctx.release_refusals.forget(item.chunk_id)
                    between_steps_release_accepted()
                ctx.chunk_views.invalidate(item.chunk_id)
                view = ctx.hub.chunk_statuses([item.chunk_id]).get(item.chunk_id)
                if view is None and not ctx.hub.chunk_definitively_missing(item.chunk_id):
                    return
            if view is not None:
                bindings = [row.binding for row in identified]
                if not _old_tenure_ended(view, item, runner_id, bindings) and not _replacement_mismatch_handoff(
                    view, item, runner_id, bindings
                ):
                    return
        except HubClientError:
            return
        self._cleanup_release(item, runner_id)

    def _cleanup_release(self, item: BindingRelease, runner_id: str) -> None:
        ctx = self.ctx
        bindings = [row.binding for row in ctx.stores.environments.identified_held_bindings(item.chunk_id)]
        if any(row.workspace_id is None for row in bindings):
            return
        workspace_ids = sorted({row.workspace_id for row in bindings if row.workspace_id is not None})
        with ExitStack() as locks:
            for workspace_id in workspace_ids:
                if not locks.enter_context(ctx.workspaces.try_acquisition_lock(workspace_id)):
                    return
            identified = ctx.stores.environments.identified_held_bindings(item.chunk_id)
            bindings = [row.binding for row in identified]
            if (
                any(row.workspace_id not in workspace_ids for row in bindings)
                or item.chunk_id in ctx.stores.takeover.open_takeover_chunk_ids()
            ):
                return
            try:
                view = ctx.hub.chunk_statuses([item.chunk_id]).get(item.chunk_id)
                if view is None and not ctx.hub.chunk_definitively_missing(item.chunk_id):
                    return
                if view is not None:
                    mismatch_handoff = _replacement_mismatch_handoff(view, item, runner_id, bindings)
                    if not _old_tenure_ended(view, item, runner_id, bindings) and not mismatch_handoff:
                        return
                else:
                    mismatch_handoff = False
            except HubClientError:
                return
            if mismatch_handoff:
                with ctx.stores.takeover.locked_takeover() as unit:
                    if not ctx.stores.takeover.lease_less_release_allowed(
                        item.chunk_id, unit=unit, ignore_pending_recovery=True
                    ) or not {
                        row.binding_id
                        for row in ctx.stores.environments.identified_held_bindings(item.chunk_id, unit=unit)
                    }.issubset(item.binding_ids):
                        return
                    ctx.stores.binding_recovery.complete_binding_release(
                        chunk_id=item.chunk_id,
                        route_id=item.route_id,
                        epoch=item.epoch,
                        attempt_id=item.attempt_id,
                        completed_at=ctx.clock.now(),
                        unit=unit,
                    )
                ctx.chunk_views.invalidate(item.chunk_id)
                return
            handoff = view is not None and _replacement_handoff(view, item, runner_id, bindings)
            if not handoff and (
                not {row.binding_id for row in identified}.issubset(item.binding_ids)
                or ctx.stores.lease_record.active_lease_for_chunk(item.chunk_id) is not None
            ):
                return
            for binding in bindings:
                assert binding.workspace_id is not None
                holders = [
                    row
                    for row in ctx.host_stores.runner_audit.held_workspace_bindings_with_runner(binding.workspace_id)
                    if row.binding.environment_id == binding.environment_id
                ]
                if len(holders) != 1 or holders[0].runner_id != runner_id or holders[0].binding != binding:
                    return
                if not handoff and ctx.workspaces.provider(binding.workspace_id) is None:
                    return
            for index, binding in enumerate(() if handoff else bindings):
                provider = ctx.workspaces.provider(binding.workspace_id)
                assert provider is not None
                provider.release(binding.environment_id)
                ctx.stores.environments.record_release(
                    chunk_id=item.chunk_id,
                    environment_id=binding.environment_id,
                    released_at=binding.release_instant(ctx.clock.now()),
                )
                if ctx.env_release.events is not None:
                    ctx.env_release.events.publish_environment_changed(
                        item.chunk_id, binding.environment_id, cause="released"
                    )
                if index == 0:
                    _CP_RELEASE_BINDING.reached()
            ctx.stores.binding_recovery.complete_binding_release(
                chunk_id=item.chunk_id,
                route_id=item.route_id,
                epoch=item.epoch,
                attempt_id=item.attempt_id,
                completed_at=ctx.clock.now(),
            )
            ctx.chunk_views.invalidate(item.chunk_id)

    def _admit(self, item: BindingRecovery, observed: Lease) -> bool:
        ctx = self.ctx
        with ctx.stores.takeover.locked_takeover() as unit:
            if (
                ctx.stores.takeover.open_takeover_for_chunk(item.chunk_id, unit=unit) is not None
                or ctx.stores.takeover.binding_recovery_pending(item.chunk_id, unit=unit)
                or not ctx.stores.takeover.recovery_lease_ask_clear(observed, unit=unit)
            ):
                return False
            identified = ctx.stores.environments.identified_held_bindings(item.chunk_id, unit=unit)
            if tuple(row.binding_id for row in identified) != item.binding_ids or not self._dormant(observed):
                return False
            ctx.stores.binding_recovery.record_binding_recovery(item, recorded_at=ctx.clock.now(), unit=unit)
        return True

    def _dormant(self, lease: Lease) -> bool:
        if lease.pid is None and lease.process_start_time is None and lease.pgid is None:
            return True
        if lease.pid is None or lease.process_start_time is None or lease.pgid is None:
            return False
        return not (
            self.ctx.process.is_alive(lease.pid, lease.process_start_time) or self.ctx.process.group_alive(lease.pgid)
        )

    def _candidate(
        self, lease: Lease, runner_id: str, identified: tuple[IdentifiedBinding, ...], view: ChunkState | None
    ) -> BindingRecovery | None:
        ctx = self.ctx
        bindings = [row.binding for row in identified]
        ids = tuple(row.binding_id for row in identified)
        if any(b.workspace_id is None for b in bindings):
            return None
        if (
            view is None
            or view.status != ChunkStatus.RUNNING
            or view.route_runner_id != runner_id
            or view.route_id is None
            or view.route_workspace_id is None
            or view.route_environment_ids is None
            or view.latest_epoch is None
            or view.pause is not None
            or view.decision is not None
        ):
            return None
        if (
            view.route_environment_ids
            and len(bindings) == len(view.route_environment_ids)
            and set(view.route_environment_ids) == {b.environment_id for b in bindings}
            and all(b.workspace_id == view.route_workspace_id for b in bindings)
        ):
            return None
        return BindingRecovery(
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            route_id=view.route_id,
            epoch=view.latest_epoch,
            workspace_id=view.route_workspace_id,
            environment_ids=tuple(view.route_environment_ids),
            binding_ids=ids,
            attempt_id=Id.mint(_ATTEMPT_ID_PREFIX, ctx.clock).value,
        )

    def _replay(self, item: BindingRecovery, runner_id: str) -> None:
        ctx = self.ctx
        lease = ctx.stores.lease_record.active_lease_for_chunk(item.chunk_id)
        replacement_lease = lease is not None and lease.lease_id != item.lease_id
        old_closure = (
            ctx.stores.lease_record.closure_reason(item.lease_id) if lease is None or replacement_lease else None
        )
        if item.chunk_id in ctx.stores.takeover.open_takeover_chunk_ids():
            return
        if (
            lease is not None
            and not replacement_lease
            and (
                not self._dormant(lease)
                or lease.lease_id in ctx.stores.asks.parked_lease_ids()
                or lease.lease_id in ctx.stores.outbound.pending_submission_lease_ids()
                or lease.lease_id in ctx.stores.elicitations.in_flight_elicitations_by_lease()
                or any(ask.lease_id == lease.lease_id for ask in ctx.stores.asks.open_asks())
                or item.chunk_id in ctx.stores.escalations.open_escalation_chunk_ids()
            )
        ):
            return
        if (lease is None or replacement_lease) and old_closure is None:
            return
        try:
            view = ctx.hub.chunk_statuses([item.chunk_id]).get(item.chunk_id)
            if view is None:
                if replacement_lease or old_closure not in (None, LeaseClosureReason.RELEASED):
                    return
                if not ctx.hub.chunk_definitively_missing(item.chunk_id):
                    return
                ctx.chunk_views.invalidate(item.chunk_id)
                self._cleanup(item)
                return
            if (
                not replacement_lease
                and old_closure in (None, LeaseClosureReason.RELEASED)
                and set(ctx.stores.environments.held_binding_ids(item.chunk_id)).issubset(item.binding_ids)
                and view.status not in TERMINAL_STATUSES
                and view.route_id == item.route_id
                and view.route_runner_id == runner_id
            ):
                if not _release(ctx.hub, item):
                    if not _refused_route_still_held(ctx.hub, item, runner_id):
                        return
                    ctx.stores.binding_recovery.complete_binding_recovery(
                        chunk_id=item.chunk_id,
                        lease_id=item.lease_id,
                        route_id=item.route_id,
                        attempt_id=item.attempt_id,
                        completed_at=ctx.clock.now(),
                    )
                    return
                ctx.chunk_views.invalidate(item.chunk_id)
                _CP_RELEASE.reached()
                view = ctx.hub.chunk_statuses([item.chunk_id]).get(item.chunk_id)
                if view is None:
                    if not ctx.hub.chunk_definitively_missing(item.chunk_id):
                        return
                    ctx.chunk_views.invalidate(item.chunk_id)
                    self._cleanup(item)
                    return
            bindings = [row.binding for row in ctx.stores.environments.identified_held_bindings(item.chunk_id)]
            handoff = _replacement_handoff(view, item, runner_id, bindings)
            if (replacement_lease or (lease is None and old_closure != LeaseClosureReason.RELEASED)) and not handoff:
                return
            if not handoff and not set(ctx.stores.environments.held_binding_ids(item.chunk_id)).issubset(
                item.binding_ids
            ):
                return
            if not _old_tenure_ended(view, item, runner_id, bindings):
                return
        except HubClientError:
            return
        ctx.chunk_views.invalidate(item.chunk_id)
        self._cleanup(item)

    def _cleanup(self, item: BindingRecovery) -> None:
        ctx = self.ctx
        bindings = [row.binding for row in ctx.stores.environments.identified_held_bindings(item.chunk_id)]
        if any(b.workspace_id is None for b in bindings):
            return
        workspace_ids = sorted({b.workspace_id for b in bindings if b.workspace_id is not None})
        with ExitStack() as locks:
            for workspace_id in workspace_ids:
                if not locks.enter_context(ctx.workspaces.try_acquisition_lock(workspace_id)):
                    return
            identified = ctx.stores.environments.identified_held_bindings(item.chunk_id)
            bindings = [row.binding for row in identified]
            if any(b.workspace_id not in workspace_ids for b in bindings):
                return
            try:
                view = ctx.hub.chunk_statuses([item.chunk_id]).get(item.chunk_id)
                missing = view is None and ctx.hub.chunk_definitively_missing(item.chunk_id)
            except HubClientError:
                return
            runner_id = registered_runner_id(ctx.identity)
            if runner_id is None or (view is None and not missing):
                return
            if view is not None and not _old_tenure_ended(view, item, runner_id, bindings):
                return
            handoff = view is not None and _replacement_handoff(view, item, runner_id, bindings)
            if not handoff and not {row.binding_id for row in identified}.issubset(item.binding_ids):
                return
            for workspace_id in workspace_ids:
                others = ctx.host_stores.runner_audit.held_workspace_bindings_with_runner(workspace_id)
                runner_id = registered_runner_id(ctx.identity)
                if runner_id is None:
                    return
                for binding in (b for b in bindings if b.workspace_id == workspace_id):
                    holders = [row for row in others if row.binding.environment_id == binding.environment_id]
                    if len(holders) != 1 or holders[0].runner_id != runner_id or holders[0].binding != binding:
                        return
            lease = ctx.stores.lease_record.active_lease_for_chunk(item.chunk_id)
            if lease is not None and lease.lease_id != item.lease_id:
                if not handoff or ctx.stores.lease_record.closure_reason(item.lease_id) is None:
                    return
                lease = None
            elif lease is not None and not self._dormant(lease):
                return
            for index, binding in enumerate(() if handoff else bindings):
                provider = ctx.workspaces.provider(binding.workspace_id)
                if provider is None:
                    return
                provider.release(binding.environment_id)
                ctx.stores.environments.record_release(
                    chunk_id=item.chunk_id,
                    environment_id=binding.environment_id,
                    released_at=binding.release_instant(ctx.clock.now()),
                )
                if ctx.env_release.events is not None:
                    ctx.env_release.events.publish_environment_changed(
                        item.chunk_id, binding.environment_id, cause="released"
                    )
                if index == 0 and len(bindings) > 1:
                    _CP_FIRST_BINDING.reached()
            _CP_CLEANUP.reached()
            if lease is not None:
                Attempt(ctx, lease).close(LeaseClosureReason.RELEASED, ctx.clock.now())
            ctx.stores.binding_recovery.complete_binding_recovery(
                chunk_id=item.chunk_id,
                lease_id=item.lease_id,
                route_id=item.route_id,
                attempt_id=item.attempt_id,
                completed_at=ctx.clock.now(),
            )
