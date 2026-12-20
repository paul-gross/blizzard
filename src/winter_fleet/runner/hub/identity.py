"""The runner's identity at its hub — the id and name of its latest successful registration, and the
tenant the hub answered with.

The runner learns it from each successful registration's reply and keeps it in its store's single
identity row, so a restart with the hub unreachable keeps it. The tenant is for display: a runner
never changes tenant, so the id alone settles which world the store belongs to. Every step and
consumer reads the process holder (:class:`ICurrentRunnerIdentity`), seeded from the row at boot and
replaced at each successful one."""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.host_runner_state import HostRunnerState
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.runner_tokens import RunnerTokenRefusalReason
from winter_fleet.foundation.store.readiness import ReadinessService
from winter_fleet.runner.hub.client import ITokenIdentityReader, TokenIdentity, TokenRefusal
from winter_fleet.runner.transactions import RunnerTransaction


@domain_model
@dataclass(frozen=True)
class RunnerIdentity:
    """Who this runner is at its hub: the hub-minted ``rn_`` id, the name the hub recorded at the
    latest successful registration, when that registration succeeded by the runner's clock, and the
    tenant the hub answered with — ``None`` until a hub that names it answers."""

    runner_id: str
    runner_name: str
    registered_at: datetime
    tenant_id: str | None = None
    tenant_name: str | None = None


def answered_tenant(
    stored: RunnerIdentity | None, tenant_id: str | None, tenant_name: str | None
) -> tuple[str | None, str | None]:
    """The tenant to keep beside the runner's id: the one the hub answered with, or — when the hub
    names none, as one that predates tenants does — the one ``stored`` already holds."""
    if tenant_id is not None:
        return tenant_id, tenant_name
    if stored is not None:
        return stored.tenant_id, stored.tenant_name
    return None, None


def proves_retired(answer: TokenIdentity | TokenRefusal, runner_id: str) -> bool:
    """Whether the hub's ``answer`` about a token proves runner ``runner_id`` retired: only a refusal as ``retired``
    that names that runner. A runner merely not held under its host, or a token unknown, revoked or of another runner,
    proves nothing."""
    return (
        isinstance(answer, TokenRefusal)
        and answer.reason is RunnerTokenRefusalReason.RETIRED
        and answer.runner_id == runner_id
    )


class IReadRunnerIdentityRepository(Protocol):
    """Read the runner store's single identity row."""

    def runner_identity(self) -> RunnerIdentity | None:
        """The identity of the latest successful registration, or ``None`` when the runner has
        never registered since its store was created."""
        ...


class IWriteRunnerIdentityRepository(IReadRunnerIdentityRepository, Protocol):
    """Read-write access to the identity row — held by the registration step and the runner identity service."""

    def record_runner_identity(self, identity: RunnerIdentity) -> None:
        """Replace the single identity row with ``identity``, in one transaction."""
        ...


class IRecordRunnerRetired(Protocol):
    """Records one runner's retirement as its host's fact, which drains it; its identity row stays."""

    def record_retired(self) -> bool:
        """Record the runner retired unless it already is; whether a fact was written."""
        ...


class IRunnerIdentityStore(IWriteRunnerIdentityRepository, Protocol):
    """The runner bundle's one identity store: the row's read-write access."""

    def record_projects_answered(self, at: datetime, *, transaction: RunnerTransaction | None = None) -> None:
        """Mark the identity row's served-projects answer as stored at ``at``. Given a ``transaction``, it joins it and
        is durable when that unit commits — the registration step composes it with
        :meth:`~winter_fleet.runner.hub.served_projects.IWriteServedProjectsRepository.record_served_projects`."""
        ...


class ICurrentRunnerIdentity(Protocol):
    """The process's current runner identity."""

    def current(self) -> RunnerIdentity | None:
        """The identity of the latest successful registration this process knows, or ``None``
        before the runner's first one."""
        ...


class RunnerIdentityHolder:
    """The process-lifetime :class:`ICurrentRunnerIdentity`: seeded with an initial identity, and
    answering each newer one it is handed."""

    def __init__(self, identity: RunnerIdentity | None = None) -> None:
        self._identity = identity

    def current(self) -> RunnerIdentity | None:
        return self._identity

    def hold(self, identity: RunnerIdentity) -> None:
        """Answer ``identity`` from now on — called after the store records it, never before."""
        self._identity = identity


_current_runner_identity_conforms: type[ICurrentRunnerIdentity] = RunnerIdentityHolder


def live_runner_name(identity: ICurrentRunnerIdentity | None, configured: str) -> str:
    """The name the runner goes by now: the one the hub recorded at the latest registration, else ``configured``."""
    current = identity.current() if identity is not None else None
    return current.runner_name if current is not None else configured


@domain_model
@dataclass(frozen=True)
class HubRunnerBinding:
    """The hub id of the runner a runner scope's hub collaborators answer for."""

    runner_id: str


def seeded_runner_identity(readiness: ReadinessService, rows: IReadRunnerIdentityRepository) -> RunnerIdentityHolder:
    """Seed only from a store at schema head; a store mid-migration fails readiness, not boot."""
    registered = rows.runner_identity() if readiness.evaluate().ready else None
    return RunnerIdentityHolder(registered)


#: The states in which the runner drives no lease and delivers nothing.
REFUSING_STATES = frozenset(
    {
        IdentityState.MISMATCHED,
        IdentityState.REFUSED,
        IdentityState.NOT_HELD,
        IdentityState.TENANT_DIFFERS,
        IdentityState.VERSION_REFUSED,
    }
)


#: The refusing states that come from the host's standing at its hub rather than from the runner's token or version.
STANDING_STATES = frozenset({IdentityState.NOT_HELD, IdentityState.TENANT_DIFFERS})


#: The refusing states whose remedy is to restore the runner's token or correct its configured id.
_RESET_STATES = frozenset({IdentityState.MISMATCHED, IdentityState.REFUSED})


def judged(configured_id: str, token_runner_id: str) -> IdentityState:
    """The verdict on a token the hub resolved to ``token_runner_id``: matched when it is the configured runner."""
    return IdentityState.MATCHED if configured_id == token_runner_id else IdentityState.MISMATCHED


class HostStanding(StrEnum):
    """Whether the host's hub holds a runner under the host, judged only from an answered report whose identity
    matches the host's. ``UNKNOWN`` never refuses: an unregistered host, a hub that has not answered, or one
    from before hosts."""

    UNKNOWN = "unknown"
    HELD = "held"
    NOT_HELD = "not_held"
    TENANT_DIFFERS = "tenant_differs"


@domain_model
@dataclass(frozen=True)
class IdentityVerdict:
    """The latest identity check: its ``state``, the configured runner, the runner the token
    resolved to, when the hub last answered the check, the remedy that restores the token or the id, and —
    for a refused token or version, or a host standing that halts the runner — why."""

    state: IdentityState
    store_runner_id: str | None
    token_runner_id: str | None
    checked_at: datetime | None
    reset_command: str
    reason: str | None = None

    def refusing(self) -> bool:
        """Whether this verdict halts the runner."""
        return self.state in REFUSING_STATES

    def halted_by_standing(self) -> bool:
        """Whether this verdict halts the runner because of the host's standing at its hub."""
        return self.state in STANDING_STATES

    def refusal(self) -> str | None:
        """Why this verdict halts the runner, or ``None`` while it does not."""
        if not self.refusing():
            return None
        if self.state is IdentityState.MISMATCHED:
            return f"token belongs to runner {self.token_runner_id}, not the configured {self.store_runner_id}"
        return self.reason or str(self.state)

    def remedy(self) -> str | None:
        """``reset_command`` for a refused or mismatched token, else ``None``."""
        return self.reset_command if self.state in _RESET_STATES else None


def served_runner_state(verdict: IdentityVerdict | None) -> tuple[HostRunnerState, list[str]]:
    """A served runner's state and the reasons it is halted: ``halted`` while its identity verdict refuses, naming
    why, else ``serving``. A runner with no verdict — a host-free one — is ``serving``."""
    refusal = verdict.refusal() if verdict is not None else None
    return ("serving", []) if refusal is None else ("halted", [refusal])


def unserved_runner_state(*, held_halted: bool, start_failed: bool, host_reconciles: bool) -> HostRunnerState | None:
    """The state of a runner the host does not serve, or ``None`` for one it does not list. One held halted is
    ``start_failed`` when its latest start failed, else ``halted``. One only hosted in the store is ``starting`` on a
    host that reconciles its hosted runners; no other host would start it."""
    if held_halted:
        return "start_failed" if start_failed else "halted"
    return "starting" if host_reconciles else None


class ICurrentIdentityVerdict(Protocol):
    """The process's latest identity verdict."""

    def verdict(self) -> IdentityVerdict: ...

    def matched(self) -> bool:
        """Whether the token is verified to resolve to the configured runner, and nothing refuses it."""
        ...

    def registration_checks(self) -> bool:
        """Whether the hub has no identity read, so the registration reply is the check."""
        ...

    def token_retired(self) -> bool:
        """Whether the hub last refused the runner's token as retired."""
        ...


class IIdentityOnContact(Protocol):
    """The identity verdict a hub contact outside the loop waits on."""

    def verdict_on_contact(self, reader: ITokenIdentityReader) -> IdentityVerdict:
        """The loop's verdict once it has checked; before that, one judged from ``reader``'s answer. Whatever
        ``reader`` raises when the hub does not answer propagates."""
        ...


class IHostStandingSink(Protocol):
    """Where the host's registration step writes one runner's standing under the host."""

    def stand(self, standing: HostStanding, *, reason: str | None = None) -> None: ...


class IdentityVerdictHolder:
    """The process-lifetime identity verdict, ``UNCHECKED`` from start. Shared by the loop that
    checks it, the host tick that judges its standing, the hub client and proxy it gates, and the status that
    reports it.

    Three inputs held apart, each with its sole writer — the token's verdict (identity check, registration), the
    version refusal (registration), the host standing (host tick) — so no writer clears another's refusal; the
    verdict refuses on any, token first, then version."""

    def __init__(self, reset_command: str, *, state: IdentityState = IdentityState.UNCHECKED) -> None:
        self._lock = threading.Lock()
        self._token = IdentityVerdict(
            state=state, store_runner_id=None, token_runner_id=None, checked_at=None, reset_command=reset_command
        )
        self._version_refusal: str | None = None
        self._standing = HostStanding.UNKNOWN
        self._standing_reason: str | None = None
        self._registration_checks = False
        self._token_retired = False

    def verdict(self) -> IdentityVerdict:
        with self._lock:
            return self._composed()

    def _composed(self) -> IdentityVerdict:
        token = self._token
        if token.refusing():
            return token
        if self._version_refusal is not None:
            return replace(token, state=IdentityState.VERSION_REFUSED, reason=self._version_refusal)
        if self._standing is HostStanding.NOT_HELD:
            return replace(token, state=IdentityState.NOT_HELD, reason=self._standing_reason)
        if self._standing is HostStanding.TENANT_DIFFERS:
            return replace(token, state=IdentityState.TENANT_DIFFERS, reason=self._standing_reason)
        return token

    def matched(self) -> bool:
        return self.verdict().state is IdentityState.MATCHED

    def token_refusing(self) -> bool:
        """Whether the token's own verdict refuses — what setting the runner's token again can lift."""
        with self._lock:
            return self._token.refusing()

    def token_retired(self) -> bool:
        """Whether the token's held verdict is the hub's refusal of it as retired."""
        with self._lock:
            return self._token_retired

    def standing(self) -> HostStanding:
        with self._lock:
            return self._standing

    def registration_checks(self) -> bool:
        with self._lock:
            return self._registration_checks

    def check_by_registration(self) -> None:
        """The hub has no identity read: let the registration reply decide instead."""
        with self._lock:
            self._registration_checks = True

    def record(
        self, state: IdentityState, *, store_runner_id: str | None, token_runner_id: str, checked_at: datetime
    ) -> IdentityState:
        """Hold the token's verdict from a check the hub answered, returning the composed state it replaced."""
        with self._lock:
            was = self._composed().state
            self._token = IdentityVerdict(
                state=state,
                store_runner_id=store_runner_id,
                token_runner_id=token_runner_id,
                checked_at=checked_at,
                reset_command=self._token.reset_command,
            )
            self._token_retired = False
        return was

    def refuse(
        self, *, store_runner_id: str, reason: str, checked_at: datetime, retired: bool = False
    ) -> IdentityState:
        """Hold that the hub refused the token for ``reason`` — ``retired`` when it refused it as retired —
        returning the composed state it replaced."""
        with self._lock:
            was = self._composed().state
            self._token_retired = retired
            self._token = IdentityVerdict(
                state=IdentityState.REFUSED,
                store_runner_id=store_runner_id,
                token_runner_id=None,
                checked_at=checked_at,
                reset_command=self._token.reset_command,
                reason=reason,
            )
        return was

    def version_refused(self) -> bool:
        with self._lock:
            return self._version_refusal is not None

    def refuse_version(self, detail: str) -> IdentityState:
        """Hold the window's refusal, ``detail`` naming what to upgrade; returns the composed state it replaced."""
        with self._lock:
            was = self._composed().state
            self._version_refusal = detail
        return was

    def admit_version(self) -> IdentityState:
        with self._lock:
            was = self._composed().state
            self._version_refusal = None
        return was

    def stand(self, standing: HostStanding, *, reason: str | None = None) -> None:
        """Hold the runner's standing under its host, as the host tick last judged it."""
        with self._lock:
            self._standing = standing
            self._standing_reason = reason


_current_identity_verdict_conforms: type[ICurrentIdentityVerdict] = IdentityVerdictHolder


_host_standing_sink_conforms: type[IHostStandingSink] = IdentityVerdictHolder
