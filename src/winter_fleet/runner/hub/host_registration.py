"""The host's registration step — the head of every host tick on a host that holds a host token.

The host reports itself to its hub under its own token: its public URL, the panel's callback URIs, its workspaces
and the subscriptions it declares. The hub's first answer is recorded as the host's identity, once and never edited
(the row first, then the holder: a crash between them leaves the holder to be rebuilt from the row). A later
answer naming another host or tenant is a refusal of the host's credential, not an update.

From an answered report whose identity matches, the step judges each of the host's runners: held under the host,
not held, or standing in another tenant than the host's. It writes that standing into the runner's identity
verdict, which halts a runner the host does not hold through the same gate a token mismatch takes — alone, so the
other runners keep working. Any other outcome — a refused credential, a hub from before hosts, an answer naming
another host — leaves every runner's standing unknown, which never refuses; an unreachable or version-refusing hub
leaves the standings as they stood. The step holds its latest outcome for the host's own
reads and for the host's lane, which drains only while the host is registered with a matching identity."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.host_registration_state import HostRegistrationState
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.hub.client import (
    HostRecord,
    HostRefusalReason,
    HostRefused,
    HostReport,
    HubClientError,
    IHostReporter,
)
from winter_fleet.runner.hub.host_identity import (
    HostIdentity,
    HostIdentityAlreadyRecorded,
    HostIdentityHolder,
    IWriteHostIdentityRepository,
    adopted,
)
from winter_fleet.runner.hub.identity import HostStanding, ICurrentRunnerIdentity, IHostStandingSink
from winter_fleet.runner.hub.mark_reports import MarkReports

_log = get_logger("winter_fleet.runner.host")


@domain_model
@dataclass(frozen=True)
class HostRegistrationStatus:
    """The host registration step's latest outcome: its ``state``, when the hub last answered a report with the
    host's identity, the name and runners that answer held, and — short of registered — why."""

    state: HostRegistrationState
    answered_at: datetime | None = None
    host_name: str | None = None
    held_runner_ids: tuple[str, ...] = ()
    detail: str | None = None
    #: The refusal the hub last answered, carried while later reports go unanswered; ``None`` once it answers otherwise.
    refused_as: HostRegistrationState | None = None

    def registered(self) -> bool:
        """Whether the host holds a host token — every state but unregistered, whatever the hub last answered."""
        return self.state is not HostRegistrationState.UNREGISTERED

    def reads_sessions(self) -> bool:
        """Whether the host reads sign-ins under its recorded identity: once answered as itself, and while the hub
        cannot be reached or before its first answer since a start — not while the hub refuses the host, answers as
        another, predates hosts, or refuses its version."""
        if self.refused_as is not None:
            return False
        return self.state in (
            HostRegistrationState.REGISTERED,
            HostRegistrationState.PENDING,
            HostRegistrationState.UNREACHABLE,
        )

    def refusal_held(self) -> HostRegistrationState | None:
        """The refusal a failed report leaves standing: this status's own, or the one it carried."""
        if self.state in _REFUSALS:
            return self.state
        return self.refused_as

    def answered_as_this_host(self) -> bool:
        """Whether the latest report was answered with the identity the host holds."""
        return self.state is HostRegistrationState.REGISTERED

    def drains(self) -> bool:
        """Whether the host's lane may push: only while the hub answers as this host."""
        return self.answered_as_this_host()


#: The answers refusing the host, under which it reads no sessions.
_REFUSALS = frozenset(
    {HostRegistrationState.REFUSED, HostRegistrationState.NO_HOSTS, HostRegistrationState.VERSION_REFUSED}
)


class ICurrentHostRegistration(Protocol):
    """The host registration step's latest outcome, read by the host's lane, its routes and its panel."""

    def current(self) -> HostRegistrationStatus: ...


class HostRegistrationHolder:
    """The process-lifetime :class:`ICurrentHostRegistration`, written by the host tick and read by request threads."""

    def __init__(self, status: HostRegistrationStatus) -> None:
        self._lock = threading.Lock()
        self._status = status

    @classmethod
    def for_host(cls, *, registered: bool) -> HostRegistrationHolder:
        """A holder for a host that does or does not hold a host token, before its first report."""
        state = HostRegistrationState.PENDING if registered else HostRegistrationState.UNREGISTERED
        return cls(HostRegistrationStatus(state=state))

    def current(self) -> HostRegistrationStatus:
        with self._lock:
            return self._status

    def hold(self, status: HostRegistrationStatus) -> HostRegistrationStatus:
        """Answer ``status`` from now on, returning the one it replaced."""
        with self._lock:
            was, self._status = self._status, status
        return was


_current_host_registration_conforms: type[ICurrentHostRegistration] = HostRegistrationHolder


class IWatchRetiredRunner(Protocol):
    """Records one runner's retirement once the hub proves it retired."""

    def record_if_retired(self) -> bool: ...


class IRunnerRetirements(Protocol):
    """Each of the host's runners' retirement watch, from that runner's own scope."""

    def of(self, runner_id: str) -> IWatchRetiredRunner | None:
        """The watch of the runner ``runner_id`` names; ``None`` for one the host holds no open scope of."""
        ...


class IStandingRunner(Protocol):
    """One of the host's runners, as the registration step judges it: its configured id, the identity its own
    registration recorded, and the verdict its standing under the host folds into."""

    @property
    def runner_id(self) -> str: ...
    @property
    def identity(self) -> ICurrentRunnerIdentity: ...
    @property
    def identity_verdict(self) -> IHostStandingSink: ...


def status_after_refusal(answer: HostRefused, prior: HostRegistrationStatus) -> tuple[HostRegistrationStatus, bool]:
    """Return the refusal status and whether runner standings must become unknown."""
    if answer.reason is HostRefusalReason.VERSION_REFUSED:
        return HostRegistrationStatus(
            state=HostRegistrationState.VERSION_REFUSED,
            answered_at=prior.answered_at,
            host_name=prior.host_name,
            held_runner_ids=prior.held_runner_ids,
            detail=answer.detail,
        ), False
    state = (
        HostRegistrationState.NO_HOSTS
        if answer.reason is HostRefusalReason.NOT_FOUND
        else HostRegistrationState.REFUSED
    )
    return HostRegistrationStatus(state=state, detail=f"{answer.status}: {answer.detail}"), True


def standing_of(
    runner_id: str, tenant_id: str | None, record: HostRecord, identity: HostIdentity
) -> tuple[HostStanding, str | None]:
    """The standing of runner ``runner_id`` — whose recorded identity stands in ``tenant_id``, ``None`` when it
    recorded none — under the host ``record`` answers for, and why it halts the runner when it does."""
    if runner_id not in {held.runner_id for held in record.runners}:
        return HostStanding.NOT_HELD, f"not held under this host ({identity.host_id}) at its hub"
    if tenant_id is not None and tenant_id != identity.tenant_id:
        return (
            HostStanding.TENANT_DIFFERS,
            f"stands in tenant {tenant_id}, not the host's tenant {identity.tenant_id}",
        )
    return HostStanding.HELD, None


@dataclass
class HostRegistration:
    """Report the host, record its identity from the first answer, judge each runner's standing, and send the mark's
    icon if the answer asks for it.

    ``client`` is ``None`` on a host with no host token, and the step then does nothing."""

    client: IHostReporter | None
    report: Callable[[], HostReport]
    identities: IWriteHostIdentityRepository
    identity: HostIdentityHolder
    status: HostRegistrationHolder
    runners: Callable[[], Sequence[IStandingRunner]]
    retirements: IRunnerRetirements
    clock: IClock
    marks: MarkReports
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def run(self) -> None:
        if self.client is None:
            return
        # The start-up report and the host tick's never interleave.
        with self._lock:
            try:
                self._run(self.client)
            except Exception:
                # A raise must not reach the host tick's other steps.
                _log.exception("host registration failed — continuing the host tick")

    def _run(self, client: IHostReporter) -> None:
        try:
            report = self.report()
            answer = client.report(report)
        except HubClientError as exc:
            # An outage: the standings judged from the last answer hold, a refusal among them.
            current = self.status.current()
            self._hold(
                HostRegistrationStatus(
                    state=HostRegistrationState.UNREACHABLE,
                    answered_at=current.answered_at,
                    host_name=current.host_name,
                    held_runner_ids=current.held_runner_ids,
                    detail=str(exc),
                    refused_as=current.refusal_held(),
                )
            )
            return
        if isinstance(answer, HostRefused):
            status, unknown = status_after_refusal(answer, self.status.current())
            if unknown:
                self._unknown_standings()
            self._hold(status)
            return
        now = self.clock.now()
        try:
            identity = self._identity_for(answer, now)
        except HostIdentityAlreadyRecorded as exc:
            self._unknown_standings()
            self._hold(HostRegistrationStatus(state=HostRegistrationState.REFUSED, detail=exc.refusal()))
            return
        self._hold(
            HostRegistrationStatus(
                state=HostRegistrationState.REGISTERED,
                answered_at=now,
                host_name=answer.host_name,
                held_runner_ids=tuple(held_runner.runner_id for held_runner in answer.runners),
            )
        )
        for runner in self.runners():
            own = runner.identity.current()
            standing, reason = standing_of(runner.runner_id, own.tenant_id if own else None, answer, identity)
            runner.identity_verdict.stand(standing, reason=reason)
            if standing is HostStanding.NOT_HELD:
                self._record_if_retired(runner)
        self.marks.host_answered(report.mark, wanted=answer.mark_icon_wanted, hub=client)

    def _record_if_retired(self, runner: IStandingRunner) -> None:
        """A runner not held may be retired, or only awaiting adoption: it is recorded retired only on the hub's
        proof. A failed record stays this runner's — the next tick retries — and reaches neither the other runners nor
        the tick's other steps."""
        retirement = self.retirements.of(runner.runner_id)
        if retirement is None:
            return
        try:
            retirement.record_if_retired()
        except Exception:
            _log.exception("recording a retired runner's retirement failed", runner_id=runner.runner_id)

    def _identity_for(self, answer: HostRecord, now: datetime) -> HostIdentity:
        """The host's identity per ``answer``, from a first answer; raises :class:`HostIdentityAlreadyRecorded`."""
        held = self.identity.current()
        if held is None:
            offered = adopted(None, answer.host_id, answer.tenant_id, now)
            try:
                # The row first, then the holder: a crash between them leaves the holder rebuilt from the row.
                self.identities.record_host_identity(offered)
                held = offered
            except HostIdentityAlreadyRecorded as exc:
                held = exc.held
            self.identity.hold(held)
        return adopted(held, answer.host_id, answer.tenant_id, now)

    def _unknown_standings(self) -> None:
        for runner in self.runners():
            runner.identity_verdict.stand(HostStanding.UNKNOWN)

    def _hold(self, status: HostRegistrationStatus) -> None:
        was = self.status.hold(status)
        if was.state is status.state:
            return
        if status.state is HostRegistrationState.REGISTERED:
            _log.info("host registered at its hub", host_name=status.host_name, was=str(was.state))
        else:
            _log.warning("host not registered at its hub", state=str(status.state), detail=status.detail)
