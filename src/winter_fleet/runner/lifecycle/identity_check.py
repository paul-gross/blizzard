"""The identity check — the head of every tick, before any other hub call.

Each tick asks the hub which runner the bearer token belongs to and compares that id with the configured one. A
mismatch or a refused token stops the runner driving leases or delivering facts until the next tick resolves it; an
outage leaves the verdict and the ``fleet`` flags as they stood. A match backfills the row's tenant and applies the
hub's flags. A hub forward outside the loop judges its first contact the same way (:class:`ProxyIdentityCheck`)."""

from __future__ import annotations

import threading
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.runner_tokens import RunnerTokenRefusalReason
from winter_fleet.runner.hub.client import (
    HubClientError,
    IdentityRouteMissing,
    ITokenIdentityReader,
    TokenIdentity,
    TokenRefusal,
)
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.held_token import HubTokenHolder, TokenRefresh
from winter_fleet.runner.hub.identity import (
    ICurrentIdentityVerdict,
    IdentityVerdict,
    IdentityVerdictHolder,
    IWriteRunnerIdentityRepository,
    RunnerIdentity,
    RunnerIdentityHolder,
    answered_tenant,
    judged,
)
from winter_fleet.runner.hub.sealed_tokens import unreadable_token

_log = get_logger("winter_fleet.runner.loop")


class IdentityCheckStores(Protocol):
    @property
    def identity(self) -> IWriteRunnerIdentityRepository: ...


class IdentityCheckConfig(Protocol):
    @property
    def runner_id(self) -> str: ...


class IdentityCheckContext(Protocol):
    """What the identity check reads and writes."""

    @property
    def config(self) -> IdentityCheckConfig: ...
    @property
    def stores(self) -> IdentityCheckStores: ...
    @property
    def clock(self) -> IClock: ...
    @property
    def token_identity(self) -> ITokenIdentityReader: ...
    @property
    def identity(self) -> RunnerIdentityHolder: ...
    @property
    def identity_verdict(self) -> IdentityVerdictHolder: ...
    @property
    def hub_token(self) -> HubTokenHolder: ...
    @property
    def flags(self) -> FlagsHolder: ...


def log_transition(holder: IdentityVerdictHolder, was: IdentityState) -> None:
    """Log a verdict that changed state, once per change, naming both ids and the remedy."""
    verdict = holder.verdict()
    if verdict.state is was:
        return
    if verdict.state is IdentityState.MISMATCHED:
        _log.warning(
            "runner refuses to work: its token belongs to another runner than the configured one",
            store_runner_id=verdict.store_runner_id,
            token_runner_id=verdict.token_runner_id,
            reset_command=verdict.reset_command,
        )
    elif verdict.state is IdentityState.REFUSED:
        _log.warning(
            "runner refuses to work: the hub refuses its token",
            store_runner_id=verdict.store_runner_id,
            reason=verdict.reason,
            reset_command=verdict.reset_command,
        )
    elif verdict.state is IdentityState.VERSION_REFUSED:
        _log.warning("runner refuses to work: the hub's version window refuses it", reason=verdict.reason)
        return
    elif verdict.state is IdentityState.MATCHED:
        _log.info(
            "runner identity verified",
            runner_id=verdict.token_runner_id,
            was=str(was),
        )
        return


class ForeignStoreKind(StrEnum):
    """How a store naming a runner none of ours is foreign: ``MIXED`` also names one of ours (the wrong file),
    ``ALIEN`` names only foreign runners (the wrong id or token)."""

    MIXED = "mixed"
    ALIEN = "alien"


@domain_model
@dataclass(frozen=True)
class ForeignStore:
    """A store that is not ours: its ``kind``, every runner it ``named``, and the ``foreign`` ones among them."""

    kind: ForeignStoreKind
    named: tuple[str, ...]
    foreign: tuple[str, ...]


def foreign_store(named: tuple[str, ...], ours: Collection[str]) -> ForeignStore | None:
    """The foreign store ``named`` is when it holds a runner none of ``ours``; ``None`` when it names only ours or
    none. Started over, it would orphan the other's leases and backlog, so it is refused untouched."""
    foreign = tuple(runner for runner in named if runner not in ours)
    if not foreign:
        return None
    kind = ForeignStoreKind.MIXED if len(foreign) < len(named) else ForeignStoreKind.ALIEN
    return ForeignStore(kind=kind, named=named, foreign=foreign)


def reset_hazard(reset: str, runner_id: str) -> str:
    """What ``reset`` costs ``runner_id``: a fresh store, dropping every fact below the hub's high-water mark."""
    return (
        f"`{reset}` sets the store aside and starts {runner_id} on a fresh one, dropping every fact below the hub's "
        "high-water mark, so use it only for a runner with no history"
    )


def host_store_verdict(
    named: Collection[str], hosted: Collection[str], file_ids: Collection[str]
) -> ForeignStore | None:
    """Whether a store is the host's, judged once over its identity rows (``named``, oldest first), its hosted runners
    (``hosted``, added or retired) and the ids its host file's ``[[runner]]`` entries carry (``file_ids``). A store that
    hosts no runner yet is judged against the file; one hosting runners is foreign when an identity row names a runner
    it never hosted, or when the file names runners and shares none with it. ``None`` when the store is ours."""
    ordered = tuple(named)
    if not hosted:
        return foreign_store(ordered, set(file_ids))
    if (stray := foreign_store(ordered, set(hosted))) is not None:
        return stray
    if file_ids and not set(file_ids) & set(hosted):
        held = tuple(sorted(hosted))
        return ForeignStore(kind=ForeignStoreKind.ALIEN, named=held, foreign=held)
    return None


def foreign_store_reason(verdict: ForeignStore, runner_id: str, reset: str) -> str:
    """Why the store ``verdict`` judged foreign is not ``runner_id``'s. A mixed store is restored, never ``reset``; an
    alien one is fixed by correcting the id, ``reset`` named there with its hazard."""
    if verdict.kind is ForeignStoreKind.MIXED:
        return (
            f"the store names runners {', '.join(verdict.named)}, and {', '.join(verdict.foreign)} is configured by "
            f"no [[runner]] of this host; it cannot be told apart from {runner_id}'s, so it is left untouched — "
            "stop and restore the right store"
        )
    return (
        f"the store belongs to runner {', '.join(verdict.named)}, not the configured {runner_id}; correct the `id` "
        f"in the host file to {verdict.named[0]}. {reset_hazard(reset, runner_id)}"
    )


def check_token(
    reader: ITokenIdentityReader,
    configured_id: str,
    verdict: IdentityVerdictHolder,
    now: datetime,
) -> TokenIdentity | None:
    """Ask the hub which runner the token belongs to, judge it against the configured runner, and hold
    the verdict. Returns the hub's answer; ``None`` when the hub refused the token — held as a refusal of its
    own, re-checked each tick — or has no identity read, left to the registration reply. Raises
    :class:`HubClientError` when the hub does not answer, and the verdict stands."""
    try:
        answer = reader.identity()
    except IdentityRouteMissing:
        verdict.check_by_registration()
        return None
    if isinstance(answer, TokenRefusal):
        was = verdict.refuse(
            store_runner_id=configured_id,
            reason=_refused(answer),
            checked_at=now,
            retired=answer.reason is RunnerTokenRefusalReason.RETIRED,
        )
        log_transition(verdict, was)
        return None
    was = verdict.record(
        judged(configured_id, answer.runner_id),
        store_runner_id=configured_id,
        token_runner_id=answer.runner_id,
        checked_at=now,
    )
    log_transition(verdict, was)
    return answer


class TickScope(StrEnum):
    """How much of a tick runs after the identity check; the local steps run in every scope."""

    RUN_ALL = "run_all"
    REGISTRATION_ONLY = "registration_only"
    SKIP = "skip"


def tick_scope(verdict: IdentityVerdict, *, registration_checks: bool) -> TickScope:
    """A refusing verdict drives no lease and delivers nothing; the registration still runs where only its reply can
    lift the refusal — a hub with no identity read (``registration_checks``), or a refused version."""
    if not verdict.refusing():
        return TickScope.RUN_ALL
    if registration_checks or verdict.state is IdentityState.VERSION_REFUSED:
        return TickScope.REGISTRATION_ONLY
    return TickScope.SKIP


@dataclass(frozen=True)
class IdentityCheck:
    """Verify that the token resolves to the configured runner, filling in the tenant a matching answer names and
    applying the hub's ``fleet`` flags."""

    ctx: IdentityCheckContext

    def run(self) -> None:
        ctx = self.ctx
        _take_up_a_replaced_token(ctx.hub_token)
        if (key_id := ctx.hub_token.unreadable_key()) is not None:
            was = ctx.identity_verdict.refuse(
                store_runner_id=ctx.config.runner_id,
                reason=unreadable_token(key_id),
                checked_at=ctx.clock.now(),
            )
            log_transition(ctx.identity_verdict, was)
            return
        try:
            answer = check_token(
                ctx.token_identity,
                ctx.config.runner_id,
                ctx.identity_verdict,
                ctx.clock.now(),
            )
        except HubClientError:
            return  # unreachable — the verdict stands
        if answer is not None and ctx.identity_verdict.matched():
            ctx.flags.apply_fleet_answer(answer.fleet_flags)
        stored = ctx.stores.identity.runner_identity()
        if answer is None or stored is None or stored.runner_id != answer.runner_id:
            return
        tenant_id, tenant_name = answered_tenant(stored, answer.tenant_id, answer.tenant_name)
        refreshed = replace(stored, tenant_id=tenant_id, tenant_name=tenant_name)
        if refreshed != stored:
            _record(ctx, refreshed)


class ProxyIdentityCheck:
    """The identity check a hub forward outside the loop runs until the loop has checked. A match is remembered
    for the process; any other answer forwards nothing and is asked again next time. It writes nothing: the
    verdict stays the loop's, which prevails once it has checked."""

    def __init__(self, configured_id: str, verdict: ICurrentIdentityVerdict, clock: IClock) -> None:
        self._configured_id = configured_id
        self._verdict = verdict
        self._clock = clock
        self._lock = threading.Lock()
        self._matched: IdentityVerdict | None = None

    def verdict_on_contact(self, reader: ITokenIdentityReader) -> IdentityVerdict:
        current = self._verdict.verdict()
        if current.state is not IdentityState.UNCHECKED or self._verdict.registration_checks():
            return current
        with self._lock:
            if self._matched is not None:
                return self._matched
        try:
            answer = reader.identity()
        except IdentityRouteMissing:
            return current
        if isinstance(answer, TokenRefusal):
            return replace(
                current,
                state=IdentityState.REFUSED,
                store_runner_id=self._configured_id,
                checked_at=self._clock.now(),
                reason=_refused(answer),
            )
        judged_now = replace(
            current,
            state=judged(self._configured_id, answer.runner_id),
            store_runner_id=self._configured_id,
            token_runner_id=answer.runner_id,
            checked_at=self._clock.now(),
        )
        if judged_now.state is IdentityState.MATCHED:
            with self._lock:
                self._matched = judged_now
        return judged_now


def _refused(refusal: TokenRefusal) -> str:
    return f"the hub refuses this runner's token ({refusal.reason})"


def _record(ctx: IdentityCheckContext, identity: RunnerIdentity) -> None:
    # The row first, then the holder: a crash between them leaves the holder to be rebuilt from the row.
    ctx.stores.identity.record_runner_identity(identity)
    ctx.identity.hold(identity)


def _take_up_a_replaced_token(token: HubTokenHolder) -> None:
    """Take up the stored token when its row has moved, so the check below runs with the replaced one."""
    refresh = token.refresh()
    if refresh is TokenRefresh.SWITCHED:
        _log.info("runner token replaced in the host store: checking its identity with the new one")
    elif refresh is TokenRefresh.UNREADABLE:
        _log.debug("runner token row does not open under the host's key: refusing until its token is set again")
