"""Fleet-registry domain — runner addition, registration, liveness, and the pause brake.

A runner's ``runner_id`` is the hub-minted ``rn_`` id, its one identity. Derived rather than stored:
**liveness** (``last_seen_at`` against a staleness threshold, at read time), **never connected** (no
``registered_at``), **paused** and **retired** (the newest appended fact), and **external subscription
usage**. ``token_hash`` is the one mutable exception; a revoked hash is kept as a fact."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.marks import Mark
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.runner_connection import RunnerConnection
from winter_fleet.foundation.runner_tokens import RunnerTokenRefusalReason
from winter_fleet.foundation.runner_version import RunnerVersionStanding, VersionRefusalReason
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.foundation.usage_windows import admit_usage_window
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.domain.runners.version import VersionJudgement


def _usage_stale(sampled_at: datetime, *, now: datetime, stale_after: timedelta) -> bool:
    """The per-subscription staleness gate, applied independently for every slug: a record older than
    ``stale_after`` — the hub's usage staleness threshold (:class:`LiveUsageStaleAfter`) — reads stale."""
    return (as_utc(now) - as_utc(sampled_at)) > stale_after


#: The one miss reason surfaced as a per-slug ``condition``.
CREDENTIAL_LAPSED_CONDITION = SampleMissReason.CREDENTIAL_LAPSED


class ClaimBar(StrEnum):
    """The runner-level reasons the hub refuses a runner any claim, in the order it checks them."""

    UNREGISTERED = "unregistered"
    RETIRED = "retired"
    VERSION_REFUSED = "version_refused"
    PAUSED = "paused"


class RunnerState(StrEnum):
    """A registration's lifecycle state, derived from its row. A runner the hub never added has no
    row and so no state: every operator verb on it is an unknown id. An added runner that has never
    registered has a row and a state, and is never connected (:meth:`RunnerRegistration.never_connected`)."""

    UNENROLLED = "unenrolled"
    ENROLLED = "enrolled"
    #: A retired runner may still carry a token an enrollment that raced the retire minted; reinstating revokes it, so
    #: a reinstated runner is always unenrolled.
    RETIRED = "retired"


class RunnerVerb(StrEnum):
    """Every verb that acts on a registration. The fleet brake (pause and resume) is one verb:
    a declarative fact appended whichever way it is set."""

    ENROLL = "enroll"
    REVOKE_TOKEN = "revoke-token"
    BRAKE = "brake"
    RETIRE = "retire"
    REINSTATE = "reinstate"
    #: The runner's own contact — every route a runner calls for itself, from registration to federation.
    CONTACT = "contact"


_ACTIVE_VERBS = frozenset({RunnerVerb.BRAKE, RunnerVerb.RETIRE, RunnerVerb.ENROLL, RunnerVerb.CONTACT})

#: Which verbs are legal from which state; :class:`RunnerRegistration` refuses what the state alone cannot.
RUNNER_VERBS: Mapping[RunnerState, frozenset[RunnerVerb]] = {
    RunnerState.UNENROLLED: _ACTIVE_VERBS,
    RunnerState.ENROLLED: _ACTIVE_VERBS | {RunnerVerb.REVOKE_TOKEN},
    RunnerState.RETIRED: frozenset(
        {RunnerVerb.BRAKE, RunnerVerb.RETIRE, RunnerVerb.REINSTATE, RunnerVerb.REVOKE_TOKEN}
    ),
}


@domain_model
@dataclass(frozen=True)
class LifecycleFact:
    """A retire (``retired=True``) or reinstate (``retired=False``) fact to append."""

    runner_id: str
    retired: bool
    at: datetime
    by: str


@domain_model
@dataclass(frozen=True)
class RecordedPause:
    """One pause-family fact as recorded: the fleet brake (``local=False``) or the runner's own
    local brake (``local=True``), engaged (``paused=True``) or released. ``key`` is a natural key
    unique across both brakes' facts; ``reason`` is carried by a local brake alone."""

    key: str
    at: datetime
    runner_id: str
    local: bool
    paused: bool
    by: str | None
    reason: str | None = None


@domain_model
@dataclass(frozen=True)
class TokenRevocation:
    """Revoke the runner's current token: record its hash as revoked and null it, in one write."""

    runner_id: str
    at: datetime
    by: str


@domain_model
@dataclass(frozen=True)
class TokenRotation:
    """Enroll a fresh token hash. Any hash it replaces is recorded as revoked in the same write,
    so rotating is revoking: the old token is refused from that instant. The write lands only
    while the runner still stands at ``expected_lifecycle`` — the version the enrollment was
    decided on — and is refused with :class:`RunnerLifecycleConflict` once it has moved."""

    runner_id: str
    token_hash: str
    at: datetime
    by: str
    expected_lifecycle: int


@domain_model
@dataclass(frozen=True)
class RunnerAddition:
    """Add a runner: a never-connected registration under ``runner_id`` and its initial ``name``,
    holding ``token_hash`` — the hash of the bearer token minted with the id — recorded as added
    ``at`` by ``by``, serving what ``served`` declares until a registration declares otherwise."""

    runner_id: str
    name: str
    token_hash: str
    at: datetime
    by: str
    served: tuple[ServedEntry, ...] = ()
    #: The host the runner is added under; ``None`` for a runner that stands alone.
    host_id: str | None = None


def declared_name(name: str | None) -> str | None:
    """The name a registration records: ``name`` without its surrounding whitespace, or ``None`` —
    keeping the name the registry already holds — when the runner declares none or a blank one."""
    return (name or "").strip() or None


@domain_model
@dataclass(frozen=True)
class RunnerRegistration:
    """A fleet-registry row with its two **derived** brakes: ``hub_paused``, the fleet's own,
    which a runner adheres to and which also refuses that runner's claim (#44); and ``locally_paused``,
    the runner's own, which the hub only reads. Either stops new claims, so a reader asking "is it
    claiming?" wants both. ``locally_paused_by``/``_reason`` populate only alongside a *true* brake."""

    runner_id: str
    #: The runner's display name — not unique; nothing keys on it.
    name: str
    added_at: datetime
    hub_paused: bool
    #: Who added the runner; ``None`` when the hub recorded no one.
    added_by: str | None = None
    #: These three stay ``None`` until the runner first registers (:meth:`never_connected`).
    workspace_id: str | None = None
    registered_at: datetime | None = None
    last_seen_at: datetime | None = None
    locally_paused: bool = False
    locally_paused_by: str | None = None
    locally_paused_reason: str | None = None
    #: The enrolled bearer token's sha256 hex digest — never the plaintext, which the
    #: hub keeps no copy of. ``None`` for an unenrolled runner.
    token_hash: str | None = None
    #: The runner's reported environment-pool size, refreshed in place on each
    #: re-registration so a config change converges; ``None`` when none was reported.
    env_capacity: int | None = None
    #: The runner's own browser-reachable base URL — ``None`` when never registered.
    public_url: str | None = None
    #: The runner's allowed redirect URIs — the open-redirect guard a presented
    #: ``redirect_uri`` is exact-matched against. Empty for a runner that has registered none.
    redirect_uris: tuple[str, ...] = ()
    #: Every declared subscription's newest reported sample, raw, one per slug —
    #: staleness is applied per slug at derive time, not here.
    subscription_usage: tuple[SubscriptionUsageSample, ...] = ()
    #: Every declared subscription's newest reported miss, one per slug — unioned with the samples at derive time.
    subscription_usage_misses: tuple[SubscriptionUsageMiss, ...] = ()
    #: The runner's reported capability snapshot — every harness/tier it can execute right now.
    capabilities: tuple[RunnerCapability, ...] = ()
    shell_checks: bool = False
    #: The declared subscription roster — ``None`` for no roster, ``()`` for none declared.
    declared_subscriptions: tuple[DeclaredSubscription, ...] | None = None
    #: The roster a hosted runner's usage is rendered against — its host's entry for the slug it registered — in place
    #: of ``declared_subscriptions``, which stays the runner's own declaration; ``None`` for a runner standing alone.
    usage_roster: tuple[DeclaredSubscription, ...] | None = None
    #: Derived from the newest lifecycle fact; ``retired_at``/``retired_by`` populate only while retired.
    retired: bool = False
    retired_at: datetime | None = None
    retired_by: str | None = None
    #: The id of the newest lifecycle fact, ``0`` for a runner with none — the version a lifecycle or roster write
    #: decided on this registration is conditioned on.
    lifecycle_version: int = 0
    #: The node names the runner declared it holds for a human decision — reported, never enforced, by the hub.
    gates: tuple[str, ...] = ()
    #: The served declaration: every entry the runner declared, each with the project it resolved to. Empty serves
    #: nothing, and so does an entry that resolved to no project.
    served: tuple[ServedEntry, ...] = ()
    #: The host the runner stands under; ``None`` for a runner that stands alone.
    host_id: str | None = None
    #: The bindings the runner last declared, as sent — ``None`` when it sent none.
    bindings: tuple[RunnerBinding, ...] | None = None
    #: The slug of the host subscription the bindings spend, as last sent; ``None`` when it named none.
    subscription: str | None = None
    #: The agents the runner last declared it runs at once, shared by its bindings; ``None`` when it sent none.
    agents: int | None = None
    #: The throttles the runner last reported as saying no to new work, one per throttle — empty when it reported none
    #: or predates the field. Superseded whole on every registration; the runner's assertion, never a setting.
    declining: tuple[RunnerDeclining, ...] = ()
    #: The version the latest judged registration reported; ``None`` when it reported none.
    reported_version: str | None = None
    #: Why the window refused the latest judged registration; ``None`` when it was admitted, or never judged.
    version_refusal: VersionRefusalReason | None = None
    #: When the latest registration was judged; ``None`` when none ever was.
    version_judged_at: datetime | None = None
    #: The runner's own mark, as last accepted; ``None`` for none.
    mark: Mark | None = None

    def version_standing(self) -> RunnerVersionStanding | None:
        """``None`` for a runner never registered nor judged."""
        if self.version_refusal is not None:
            return RunnerVersionStanding.REFUSED
        if self.version_judged_at is None and self.never_connected():
            return None
        if self.reported_version is None:
            return RunnerVersionStanding.UNVERSIONED
        return RunnerVersionStanding.IN_WINDOW

    def version_changed(self, judgement: VersionJudgement) -> bool:
        return (
            self.version_judged_at is None
            or judgement.reported_version != self.reported_version
            or (None if judgement.refusal is None else judgement.refusal.reason) != self.version_refusal
        )

    def registration_changes(
        self,
        report: RunnerReport,
        *,
        served: tuple[ServedEntry, ...] | None,
        judgement: VersionJudgement,
        now: datetime,
        threshold: timedelta,
    ) -> bool:
        """Whether registering ``report`` changes what the hub holds — or finds the runner offline at ``now``
        (stale beyond ``threshold``), so a reconnect surfaces. ``served`` is the resolved served declaration,
        ``None`` keeping the held one; a blank ``report.name`` keeps the held name."""
        return (
            self.version_changed(judgement)
            or not RunnerLiveness.of(self, now=now, threshold=threshold).online
            or (report.name is not None and report.name != self.name)
            or report.workspace_id != self.workspace_id
            or report.env_capacity != self.env_capacity
            or report.public_url != self.public_url
            or report.redirect_uris != self.redirect_uris
            or report.capabilities != self.capabilities
            or report.shell_checks != self.shell_checks
            or report.subscriptions != self.declared_subscriptions
            or report.gates != self.gates
            or report.bindings != self.bindings
            or report.subscription != self.subscription
            or report.agents != self.agents
            or (report.declining or ()) != self.declining
            or (served is not None and served != self.served)
            or (report.mark is not UNSET and report.mark != self.mark)
        )

    def reading_host_usage(
        self,
        samples: Iterable[SubscriptionUsageSample],
        misses: Iterable[SubscriptionUsageMiss],
        roster: Iterable[DeclaredSubscription],
    ) -> RunnerRegistration:
        """This registration as a hosted runner presents it: the usage of the host subscription it registered
        (:attr:`subscription`) read off its host's ``samples``, ``misses`` and ``roster``, in place of any rows of its
        own. A runner that registered no slug presents none."""
        slug = self.subscription
        return replace(
            self,
            subscription_usage=tuple(r for r in samples if r.slug == slug),
            subscription_usage_misses=tuple(r for r in misses if r.slug == slug),
            usage_roster=tuple(d for d in roster if d.slug == slug),
        )

    def serves(self, project_id: str) -> bool:
        """Whether some entry of the served declaration resolved to ``project_id``."""
        return any(entry.project_id == project_id for entry in self.served)

    def claim_bar(self) -> ClaimBar | None:
        """The first runner-level bar to a new claim, or ``None``: never connected, retired, refused on version, or
        paused by the hub."""
        if self.never_connected():
            return ClaimBar.UNREGISTERED
        if not self.permits(RunnerVerb.CONTACT):
            return ClaimBar.RETIRED
        if self.version_refusal is not None:
            return ClaimBar.VERSION_REFUSED
        if self.hub_paused:
            return ClaimBar.PAUSED
        return None

    def never_connected(self) -> bool:
        """Whether the runner was added but has never registered — no workspace, capabilities,
        or liveness yet. A connection condition, orthogonal to :meth:`state`."""
        return self.registered_at is None

    def state(self) -> RunnerState:
        """The lifecycle state this row derives: retired first, then whether a token is enrolled."""
        if self.retired:
            return RunnerState.RETIRED
        return RunnerState.UNENROLLED if self.token_hash is None else RunnerState.ENROLLED

    def permits(self, verb: RunnerVerb) -> bool:
        """Whether ``verb`` is legal from this registration's state (:data:`RUNNER_VERBS`)."""
        return verb in RUNNER_VERBS[self.state()]

    def refuse_if_retired(self, *, action: str) -> None:
        """Raise :class:`RunnerRetired` when this runner is retired — the one guard every
        operation a retired runner must not perform enforces, whatever token admitted the caller."""
        if not self.permits(RunnerVerb.CONTACT):
            raise RunnerRetired(self.runner_id, action=action)

    def refuse_if_never_connected(self) -> None:
        """Raise :class:`RunnerNeverConnected` when the runner has never registered — its
        declarative state (workspace, capabilities, liveness) does not exist yet."""
        if self.never_connected():
            raise RunnerNeverConnected(self.runner_id)

    def enroll(self, token_hash: str, *, by: str, at: datetime) -> TokenRotation:
        """Mint (or rotate to) ``token_hash``. A retired runner raises :class:`RunnerRetired`:
        ``reinstate`` is the one reinstatement lever."""
        if not self.permits(RunnerVerb.ENROLL):
            raise RunnerRetired(self.runner_id, action="enrollment")
        return TokenRotation(
            runner_id=self.runner_id,
            token_hash=token_hash,
            at=at,
            by=by,
            expected_lifecycle=self.lifecycle_version,
        )

    def revoke_token(self, *, by: str, at: datetime) -> TokenRevocation:
        """Revoke the held token, leaving the runner added. Raises :class:`RunnerNotEnrolled`
        when it holds none — a retired runner's is normally revoked at retire, but one an enroll
        racing the retire left behind is still revocable."""
        if not self.permits(RunnerVerb.REVOKE_TOKEN) or self.token_hash is None:
            raise RunnerNotEnrolled(self.runner_id)
        return TokenRevocation(runner_id=self.runner_id, at=at, by=by)

    def retire(self, holdings: Sequence[Route], *, force: bool, by: str, at: datetime) -> LifecycleFact | None:
        """The retire fact to append, or ``None`` on a re-run over an already-retired runner,
        which writes no second fact. ``holdings`` are the runner's live routes on chunks that
        still hold a claim; a first retire without ``force`` that finds any raises
        :class:`RunnerHoldsRoutes`. A re-run needs no ``force``: it finishes the release pass."""
        if self.state() is RunnerState.RETIRED:
            return None
        if holdings and not force:
            raise RunnerHoldsRoutes(self.runner_id, list(holdings))
        return LifecycleFact(runner_id=self.runner_id, retired=True, at=at, by=by)

    def reinstate(self, *, by: str, at: datetime) -> LifecycleFact:
        """The ``retired=False`` fact, and only the fact: the runner ends unenrolled — the service revokes any token it
        still carries in the same unit — and
        :meth:`~winter_fleet.hub.domain.execution.fleet.FleetService.reinstate` finishes the retirement's release pass
        before writing it. Raises :class:`RunnerNotRetired` unless it is retired."""
        if not self.permits(RunnerVerb.REINSTATE):
            raise RunnerNotRetired(self.runner_id)
        return LifecycleFact(runner_id=self.runner_id, retired=False, at=at, by=by)

    def refuse_federation(self, redirect_uri: str) -> None:
        """Refuse an IdP bounce to ``redirect_uri`` for this runner: :class:`UnregisteredRedirect`
        unless the URI is one it registered (the open-redirect guard), then :class:`RunnerRetired`.
        In that order, so only a caller already holding a registered redirect URI can tell a
        retired runner apart."""
        if not self.is_federation_target(redirect_uri):
            raise UnregisteredRedirect(self.runner_id)
        self.refuse_if_retired(action="federation")

    def is_federation_target(self, redirect_uri: str) -> bool:
        """Whether the IdP may bounce to ``redirect_uri`` for this runner — the URI must be one
        it registered."""
        return redirect_uri in self.redirect_uris


@domain_model
@dataclass(frozen=True)
class RunnerReport:
    """What a runner reports about itself on each registration, as it sent it — the runner analogue of
    :class:`~winter_fleet.hub.domain.runners.host.HostReport`. ``name`` is the recorded one
    (:func:`declared_name`): ``None`` keeps the held name. ``subscriptions`` and ``bindings`` are ``None``
    when the runner sent none."""

    name: str | None
    workspace_id: str
    env_capacity: int | None
    public_url: str | None
    redirect_uris: tuple[str, ...]
    capabilities: tuple[RunnerCapability, ...]
    subscriptions: tuple[DeclaredSubscription, ...] | None
    gates: tuple[str, ...]
    bindings: tuple[RunnerBinding, ...] | None
    subscription: str | None
    agents: int | None = None
    declining: tuple[RunnerDeclining, ...] | None = None
    shell_checks: bool = False
    #: ``None`` clears the held mark; :data:`UNSET` keeps it.
    mark: Mark | None | UnsetType = UNSET


@domain_model
@dataclass(frozen=True)
class RunnerCapability:
    """One harness binding a registered runner reported it can execute —
    the hub-domain mirror of the wire shape, kept import-free of it (``bzh:domain-core``).
    ``version`` is ``None`` when absent; ``default`` marks the runner's own default binding.
    ``available`` defaults ``True``: a binding that does not state otherwise is available."""

    harness_id: str
    version: str | None = None
    tiers: tuple[str, ...] = ()
    supported_models: tuple[str, ...] = ()
    default: bool = False
    available: bool = True


@domain_model
@dataclass(frozen=True)
class RunnerDeclining:
    """One throttle a registered runner reported as saying no to new work — the hub-domain mirror of the wire shape,
    kept import-free of it (``bzh:domain-core``). ``lever`` names the throttle, ``detail`` the reading alone;
    ``subscription`` and ``until`` ride their own fields, ``until`` the instant the hold expects to lift."""

    lever: str
    detail: str
    subscription: str | None = None
    until: datetime | None = None


@domain_model
@dataclass(frozen=True)
class DeclaredSubscription:
    """One provider subscription a registered runner has declared — the hub-domain mirror
    of the wire shape, kept import-free of it (``bzh:domain-core``). Its slug is the
    roster's own membership key: declared, it is a member whatever the age of its
    sample; dropped, it is not, though its reports persist."""

    slug: str
    name: str
    provider: str


@domain_model
@dataclass(frozen=True)
class RunnerBinding:
    """One project a runner serves through one workspace of its host, as the runner declared it: ``project`` by id or
    slug, and the host ``workspace_id`` it works in."""

    project: str
    workspace_id: str


@domain_model
@dataclass(frozen=True)
class ServedEntry:
    """One entry of a runner's served declaration: ``entry``, the project id or slug as declared, and
    ``project_id``, the id of the project it resolved to — ``None`` while it resolves to no project of the tenant,
    which serves nothing until a later resolution finds one. The id is what is served, so a slug change never strands
    the entry. Ids are plain strings here: ``runners`` sits below ``projects`` (``bzh:domain-package-layers``)."""

    entry: str
    project_id: str | None

    def resolved(self) -> bool:
        """Whether the entry resolved to a project."""
        return self.project_id is not None


class LiveUsageStaleAfter:
    """The hub's external-subscription-usage staleness threshold, read live: how old a usage sample or miss may be
    before the rosterless fallback reads it stale. Its default sits wider than the default offline cutoff
    (:class:`LiveOfflineCutoff`), since the sample rides a slower cadence than the liveness heartbeat. Read once per
    request or pass, then handed down as the threshold."""

    def __init__(self, read: Callable[[], int]) -> None:
        self._read = read

    def threshold(self) -> timedelta:
        return timedelta(seconds=self._read())


class LiveOfflineCutoff:
    """The hub's runner offline cutoff, read live: how long since its last contact a runner, or a host, still reads
    online. Read once per request or pass, then handed down as the threshold."""

    def __init__(self, read: Callable[[], int]) -> None:
        self._read = read

    def threshold(self) -> timedelta:
        return timedelta(seconds=self._read())


@domain_model
@dataclass(frozen=True)
class RunnerLiveness:
    """A registration paired with its clock-relative liveness."""

    registration: RunnerRegistration
    online: bool

    @classmethod
    def of(cls, registration: RunnerRegistration, *, now: datetime, threshold: timedelta) -> RunnerLiveness:
        """Online iff the runner has registered and was seen within ``threshold`` of ``now``. A
        never-connected runner is offline whatever its ``last_seen_at`` holds, so its liveness and
        :meth:`connection` never disagree.

        Both operands are coerced UTC-aware (``bzh:domain-core``)."""
        seen = registration.last_seen_at
        if registration.never_connected() or seen is None:
            return cls(registration, False)
        return cls(registration, (as_utc(now) - as_utc(seen)) <= threshold)

    def connection(self) -> RunnerConnection:
        """The runner's connection condition: never connected before its first registration,
        else online or offline by its liveness."""
        if self.registration.never_connected():
            return RunnerConnection.NEVER_CONNECTED
        return RunnerConnection.ONLINE if self.online else RunnerConnection.OFFLINE


@domain_model
@dataclass(frozen=True)
class ExternalSubscriptionUsageWindow:
    """One rate-limit window's utilization, read back off ``runner_external_usage``,
    kept import-free of the runner's shape (``bzh:domain-core``;
    ``tests/guards/test_layering.py::test_hub_does_not_import_runner``)."""

    window: str
    utilization_pct: float
    resets_at: datetime
    window_seconds: int

    @classmethod
    def admitted(cls, entry: object) -> ExternalSubscriptionUsageWindow | str:
        """One window off a runner's usage fact, or the field it is refused for
        (:func:`~winter_fleet.foundation.usage_windows.admit_usage_window`)."""
        admitted = admit_usage_window(entry)
        if isinstance(admitted, str):
            return admitted
        return cls(
            window=admitted.window,
            utilization_pct=admitted.utilization_pct,
            resets_at=admitted.resets_at,
            window_seconds=admitted.window_seconds,
        )


@domain_model
@dataclass(frozen=True)
class SubscriptionUsageSample:
    """One declared subscription's newest reported sample, raw —
    staleness is applied per record at derive time, never here, so one dead sampler's
    record cannot blank a healthy sibling's. ``name`` is the declaration's own
    operator-facing label, reported alongside ``slug`` on the fact."""

    slug: str
    name: str
    sampled_at: datetime
    windows: tuple[ExternalSubscriptionUsageWindow, ...]
    #: The one-way account fingerprint reported with the sample; ``None`` when none was reported or it was malformed.
    fingerprint: str | None = None


@domain_model
@dataclass(frozen=True)
class SubscriptionUsageMiss:
    """One declared subscription's newest reported miss, raw — staleness
    is applied at derive time, mirroring :class:`SubscriptionUsageSample`. ``reason`` is the
    sampler's closed-set miss reason; no token, refresh token, or path ever crosses on a
    miss."""

    slug: str
    name: str
    missed_at: datetime
    reason: str


@domain_model
@dataclass(frozen=True)
class PerSubscriptionUsageView:
    """One subscription's usage view — one view per declared slug with a roster, or the
    rosterless age-gated fallback without one. ``sampled_at`` is ``None`` with no surviving
    sample. ``miss_reason``/``missed_at`` carry the slug's newest miss regardless of path,
    whether or not it wins ``condition``."""

    slug: str
    name: str
    sampled_at: datetime | None
    windows: tuple[ExternalSubscriptionUsageWindow, ...]
    #: ``"credential_lapsed"`` when the newest miss outranks the newest sample; ``None`` otherwise.
    condition: SampleMissReason | None = None
    #: The slug's newest reported miss reason; ``None`` when it has none.
    miss_reason: str | None = None
    #: The slug's newest reported miss instant; ``None`` alongside ``miss_reason``.
    missed_at: datetime | None = None
    #: The slug's sample's account fingerprint; ``None`` with no sample or none reported.
    fingerprint: str | None = None

    @classmethod
    def every(
        cls, registration: RunnerRegistration, *, now: datetime, stale_after: timedelta
    ) -> tuple[PerSubscriptionUsageView, ...]:
        """Every subscription's usage view, sorted by slug: a declared roster switches
        membership from age-gated to roster-gated — every declared slug, whatever its
        sample or miss age. Without a roster, see :meth:`_rosterless_views`."""
        return cls.over(
            registration.subscription_usage,
            registration.subscription_usage_misses,
            registration.declared_subscriptions if registration.usage_roster is None else registration.usage_roster,
            now=now,
            stale_after=stale_after,
        )

    @classmethod
    def over(
        cls,
        samples: Iterable[SubscriptionUsageSample],
        misses: Iterable[SubscriptionUsageMiss],
        roster: tuple[DeclaredSubscription, ...] | None,
        *,
        now: datetime,
        stale_after: timedelta,
    ) -> tuple[PerSubscriptionUsageView, ...]:
        """:meth:`every` over any owner's newest ``samples`` and ``misses`` per slug and its declared ``roster`` —
        ``None`` for none, which switches to the rosterless fallback."""
        by_slug = {record.slug: record for record in samples}
        miss_by_slug = {record.slug: record for record in misses}
        if roster is not None:
            return cls._roster_views(roster, by_slug, miss_by_slug)
        return cls._rosterless_views(by_slug, miss_by_slug, now=now, stale_after=stale_after)

    @classmethod
    def _roster_views(
        cls,
        roster: tuple[DeclaredSubscription, ...],
        samples: dict[str, SubscriptionUsageSample],
        misses: dict[str, SubscriptionUsageMiss],
    ) -> tuple[PerSubscriptionUsageView, ...]:
        """The roster-gated membership rule — one view per declared slug, no age gate on
        either the sample or the miss; a duplicate declared slug collapses, first wins."""
        declared: dict[str, DeclaredSubscription] = {}
        for declaration in roster:
            declared.setdefault(declaration.slug, declaration)
        views: list[PerSubscriptionUsageView] = []
        for slug in sorted(declared):
            declaration = declared[slug]
            sample = samples.get(slug)
            miss = misses.get(slug)
            views.append(
                cls(
                    slug=slug,
                    name=declaration.name,
                    sampled_at=as_utc(sample.sampled_at) if sample is not None else None,
                    windows=sample.windows if sample is not None else (),
                    condition=CREDENTIAL_LAPSED_CONDITION if cls._roster_lapsed(sample, miss) else None,
                    miss_reason=miss.reason if miss is not None else None,
                    missed_at=as_utc(miss.missed_at) if miss is not None else None,
                    fingerprint=sample.fingerprint if sample is not None else None,
                )
            )
        return tuple(views)

    @classmethod
    def _rosterless_views(
        cls,
        samples: dict[str, SubscriptionUsageSample],
        misses: dict[str, SubscriptionUsageMiss],
        *,
        now: datetime,
        stale_after: timedelta,
    ) -> tuple[PerSubscriptionUsageView, ...]:
        """The rosterless membership rule, over the **union** of sample and miss rows
        per slug: a non-stale sample or a newest lapsed miss outranking it
        (or an absent sample) admits the slug; a dead or stale
        subscription with only silent (non-lapsed) misses is simply absent. Once admitted,
        a surviving sample's fields are never blanked, stale or lapsed or not."""
        views: list[PerSubscriptionUsageView] = []
        for slug in sorted(set(samples) | set(misses)):
            sample = samples.get(slug)
            miss = misses.get(slug)
            lapsed = cls._rosterless_lapsed(sample, miss, now=now, stale_after=stale_after)
            fresh_sample = sample is not None and not _usage_stale(sample.sampled_at, now=now, stale_after=stale_after)
            if not lapsed and not fresh_sample:
                continue
            if sample is not None:
                views.append(
                    cls(
                        slug=slug,
                        name=sample.name,
                        sampled_at=as_utc(sample.sampled_at),
                        windows=sample.windows,
                        condition=CREDENTIAL_LAPSED_CONDITION if lapsed else None,
                        miss_reason=miss.reason if miss is not None else None,
                        missed_at=as_utc(miss.missed_at) if miss is not None else None,
                        fingerprint=sample.fingerprint,
                    )
                )
            else:
                assert miss is not None  # narrowed by `lapsed` — `sample is None` forced the `not fresh_sample` skip
                views.append(
                    cls(
                        slug=slug,
                        name=miss.name,
                        sampled_at=None,
                        windows=(),
                        condition=CREDENTIAL_LAPSED_CONDITION,
                        miss_reason=miss.reason,
                        missed_at=as_utc(miss.missed_at),
                    )
                )
        return tuple(views)

    @staticmethod
    def _roster_lapsed(sample: SubscriptionUsageSample | None, miss: SubscriptionUsageMiss | None) -> bool:
        """``True`` iff this slug's newest miss is a ``credential_lapsed`` newer than its
        newest (or absent) sample, regardless of either record's age."""
        if miss is None or miss.reason != CREDENTIAL_LAPSED_CONDITION:
            return False
        return sample is None or as_utc(sample.sampled_at) < as_utc(miss.missed_at)

    @staticmethod
    def _rosterless_lapsed(
        sample: SubscriptionUsageSample | None,
        miss: SubscriptionUsageMiss | None,
        *,
        now: datetime,
        stale_after: timedelta,
    ) -> bool:
        """``True`` iff this slug's newest miss is a non-stale ``credential_lapsed`` newer
        than its newest (or absent) sample — the one condition worth surfacing."""
        if miss is None or miss.reason != CREDENTIAL_LAPSED_CONDITION:
            return False
        if sample is not None and as_utc(sample.sampled_at) >= as_utc(miss.missed_at):
            return False
        return not _usage_stale(miss.missed_at, now=now, stale_after=stale_after)


class IReadRunnerRegistry(Protocol):
    """Read-only registry access."""

    def get_runner(self, runner_id: str, *, transaction: Transaction | None = None) -> RunnerRegistration | None: ...
    def get_runners(self, runner_ids: Iterable[str]) -> dict[str, RunnerRegistration]:
        """Each named runner's registration, retired ones included, keyed by its id; an id with no registration is
        absent. One read per id batch, none for no ids."""
        ...

    def runners_under(
        self, host_ids: Iterable[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, list[RunnerRegistration]]:
        """Every runner standing under each named host, retired ones included, oldest added first, keyed by host id;
        a host with no runners, an unknown host, or another tenant's host is absent. One read per id batch, none for
        no ids. Joins ``transaction`` when given."""
        ...

    def runners_serving(self, project_id: str) -> frozenset[str]:
        """The ids of every runner, retired ones included, some entry of whose served declaration resolved to
        ``project_id``, read off the stored declaration alone — no lifecycle, pause, usage, or host read. Rows read
        track the runners that ever served this project, not the fleet (``bzh:page-bounded-read``); retired ones are
        kept because history names them."""
        ...

    def is_retired(self, runner_id: str) -> bool:
        """Whether ``runner_id``'s newest lifecycle fact reads retired, read without
        reconstituting the registration. A runner with no
        facts (or never added) is not retired."""
        ...

    def list_runners(
        self,
        *,
        include_retired: bool = False,
        host_id: str | None = None,
        transaction: ReadTransaction | None = None,
    ) -> list[RunnerRegistration]:
        """Every registration, oldest added first — retired runners only when ``include_retired``, and only
        those standing under ``host_id`` when it is given. Joins ``transaction`` when given."""
        ...

    def names_for(self, runner_ids: Iterable[str], *, transaction: ReadTransaction | None = None) -> dict[str, str]:
        """Each named runner's current name, keyed by its id, in one batched read; an id with no
        registration is absent from the result, never mapped to a placeholder. Joins ``transaction`` when given."""
        ...

    def list_pause_facts_since(
        self, since: datetime, *, limit: int, runners: Collection[str] | None = None
    ) -> list[RecordedPause]:
        """Every fact off the fleet's two pause-family fact tables at or after ``since``, narrowed to
        ``runners`` when given — inside the capped read, so other runners' newer facts never crowd a
        narrowed read out of its ``limit``; an empty set reads nothing. On this seam,
        not the chunk one (``bzh:repository-split``): a runner-pause fact names no chunk. Each table
        contributes its newest ``limit`` facts, so this returns up to ``2 * limit`` rows, unsorted across the two."""
        ...


class IWriteRunnerRegistry(IReadRunnerRegistry, Protocol):
    """Adds the registry writes."""

    def add(
        self,
        addition: RunnerAddition,
        *,
        expected_host: HostLifecycleVersion | None = None,
        transaction: Transaction | None = None,
    ) -> None:
        """Insert ``addition`` as a never-connected registration — its id, name, and token hash, with
        ``added_at``/``added_by`` from its ``at``/``by`` and no workspace, registration, or contact. An addition under
        a host carries ``expected_host``, that host's lifecycle version the add was decided on; a host that has moved
        past it raises :class:`~winter_fleet.hub.domain.runners.host.HostLifecycleConflict`, inserting nothing."""
        ...

    def record_registration(
        self,
        runner_id: str,
        *,
        name: str | None = None,
        workspace_id: str,
        env_capacity: int | None,
        public_url: str | None = None,
        redirect_uris: tuple[str, ...] = (),
        capabilities: tuple[RunnerCapability, ...] = (),
        shell_checks: bool = False,
        subscriptions: tuple[DeclaredSubscription, ...] | None = None,
        gates: tuple[str, ...] = (),
        projects: tuple[ServedEntry, ...] | None = None,
        bindings: tuple[RunnerBinding, ...] | None = None,
        subscription: str | None = None,
        agents: int | None = None,
        declining: tuple[RunnerDeclining, ...] | None = None,
        version: str | None = None,
        mark: Mark | None | UnsetType = UNSET,
        at: datetime,
    ) -> bool:
        """Record a registration of the added runner ``runner_id``, refreshing ``last_seen_at``, as an admitted
        ``version`` judged ``at`` (its refusal cleared); returns
        True on its first one, which also stamps ``registered_at``. ``name`` replaces the held name
        unless ``None``, ``projects`` the served declaration unless ``None``, and ``mark`` the held mark
        unless :data:`UNSET`, ``None`` clearing it; every other field is
        written on **every** registration, absent ones verbatim to null/empty, and ``subscriptions`` and
        ``bindings`` keep ``None`` vs ``()`` distinct; ``declining`` stores ``None`` as null. A ``runner_id``
        with no row raises :class:`LookupError` — a registration only ever follows an add."""
        ...

    def record_mark(self, runner_id: str, mark: Mark, *, transaction: Transaction) -> None:
        """Replace the runner's mark in ``transaction``, which holds the icon it names."""
        ...

    def record_version_refusal(
        self, runner_id: str, *, version: str | None, reason: VersionRefusalReason, at: datetime
    ) -> None:
        """Record the window's refusal of ``runner_id`` reporting ``version``, and nothing else it carried."""
        ...

    def touch_last_seen(self, runner_id: str, *, at: datetime) -> bool:
        """Refresh a registered runner's ``last_seen_at`` (the heartbeat).

        Returns False, writing nothing, if the runner is unknown or has never registered — a
        heartbeat before registration, which must not make a never-connected runner read live."""
        ...

    def record_pause(self, runner_id: str, *, paused: bool, at: datetime, by: str) -> int:
        """Append a fleet pause/resume fact; ``hub_paused`` derives from the newest.

        Returns the freshly-written ``runner_pause_facts.id`` — always writes, never a no-op."""
        ...

    def record_local_pause(
        self,
        runner_id: str,
        *,
        paused: bool,
        at: datetime,
        by: str,
        reason: str | None = None,
        transaction: Transaction | None = None,
    ) -> int:
        """Land a runner-reported local pause/start fact; ``locally_paused`` derives. Written in
        ``transaction`` when given (``bzh:transaction-participation``).

        ``reason`` is the fact's own composed cause — ``None`` for a manual
        pause/start, and always ``None`` on a start (a resume carries no reason). Returns
        the freshly-written ``runner_local_pause_facts.id``."""
        ...

    def record_lifecycle(
        self,
        runner_id: str,
        *,
        retired: bool,
        at: datetime,
        by: str,
        expected_lifecycle: int,
        expected_host: HostLifecycleVersion | None = None,
        transaction: Transaction | None = None,
    ) -> int:
        """Append a retire/reinstate fact; ``retired`` derives from the newest. Returns the freshly-written
        ``runner_lifecycle_facts.id``, the runner's new lifecycle version. Lands only while the runner stands at
        ``expected_lifecycle`` and, when given, the host at ``expected_host``; otherwise raises
        :class:`RunnerLifecycleConflict` or :class:`~winter_fleet.hub.domain.runners.host.HostLifecycleConflict`,
        appending nothing."""
        ...

    def revoke_token(
        self,
        runner_id: str,
        *,
        at: datetime,
        by: str,
        expected_lifecycle: int,
        transaction: Transaction | None = None,
    ) -> int | None:
        """Record the runner's current token hash as revoked and null it, in one transaction, while the runner stands
        at ``expected_lifecycle`` — :class:`RunnerLifecycleConflict` otherwise, revoking nothing. Returns the
        ``runner_token_revocations.id``, or ``None`` when no token was enrolled."""
        ...

    def rotate_token(self, rotation: TokenRotation) -> int | None:
        """Set the registration's bearer-token hash, recording any hash it replaces as revoked
        (stamped ``rotation.at``/``rotation.by``) in the same transaction, while the runner stands at
        ``rotation.expected_lifecycle`` — :class:`RunnerLifecycleConflict` otherwise, writing nothing. Returns the
        ``runner_token_revocations.id`` of that revocation, or ``None`` on a first enrollment."""
        ...

    def record_external_usage(
        self,
        runner_id: str,
        *,
        slug: str,
        name: str,
        sampled_at: datetime,
        windows_json: str,
        fingerprint: str | None,
        at: datetime,
        transaction: Transaction | None = None,
    ) -> None:
        """Upsert one declared subscription's newest sampled usage snapshot, keyed on
        ``(runner_id, slug)`` — refresh-in-place, not an append. ``sampled_at`` is the snapshot's own
        reported instant; ``at`` is the landing time (``bzh:injected-clock``). Never requires a known
        runner: a fact for one the registry has not seen lands anyway, and is read once it has. Written
        in ``transaction`` when given (``bzh:transaction-participation``)."""
        ...

    def record_external_usage_miss(
        self,
        runner_id: str,
        *,
        slug: str,
        name: str,
        missed_at: datetime,
        reason: str,
        at: datetime,
        transaction: Transaction | None = None,
    ) -> None:
        """Upsert one declared subscription's newest reported miss, keyed on
        ``(runner_id, slug)`` — refresh-in-place, mirroring :meth:`record_external_usage`. The
        sample row is left untouched: this is a sibling table, not an overwrite of it. Written in
        ``transaction`` when given (``bzh:transaction-participation``)."""
        ...


class DuplicateCapabilityHarness(Exception):
    """A registration naming one ``harness_id`` in more than one capability entry — refused whole."""

    def __init__(self, *, field: str, harness_id: str) -> None:
        super().__init__(f"{field}: harness_id {harness_id!r} repeats an earlier capability entry")
        self.field = field
        self.harness_id = harness_id


def refuse_duplicate_capability_harnesses(capabilities: Sequence[RunnerCapability]) -> None:
    """Raise :class:`DuplicateCapabilityHarness` at the first entry whose ``harness_id`` an earlier entry already
    named — one capability entry per harness id, compared exactly."""
    seen: set[str] = set()
    for index, capability in enumerate(capabilities):
        if capability.harness_id in seen:
            raise DuplicateCapabilityHarness(
                field=f"capabilities[{index}].harness_id", harness_id=capability.harness_id
            )
        seen.add(capability.harness_id)


class RunnerRetired(Exception):
    """The runner is retired — refused whatever token admitted the caller, keyed on its id."""

    def __init__(self, runner_id: str, *, action: str) -> None:
        super().__init__(f"runner {runner_id} is retired — {action} refused; `reinstate` it first")
        self.runner_id = runner_id


class RunnerLifecycleConflict(Exception):
    """A write was decided on a lifecycle version of the runner a newer lifecycle fact has since moved past."""

    def __init__(self, runner_id: str, *, expected: int) -> None:
        super().__init__(f"runner {runner_id} changed after it was read — run it again")
        self.runner_id = runner_id
        self.expected = expected


class RunnerHoldsRoutes(Exception):
    """A retire without ``force`` found live routes — each held chunk and its environments."""

    def __init__(self, runner_id: str, holdings: list[Route]) -> None:
        held = "; ".join(f"{r.chunk_id} (environments: {', '.join(r.environment_ids) or 'none'})" for r in holdings)
        super().__init__(f"runner {runner_id} holds {len(holdings)} chunk(s): {held} — retire with --force to release")
        self.runner_id = runner_id
        self.holdings = holdings


class RunnerNotEnrolled(Exception):
    """A token revocation targeted a runner with no enrolled token."""

    def __init__(self, runner_id: str) -> None:
        super().__init__(f"runner {runner_id} has no enrolled token to revoke")
        self.runner_id = runner_id


class RunnerNeverConnected(Exception):
    """A read of a runner's declarative state found a runner added but never registered."""

    def __init__(self, runner_id: str) -> None:
        super().__init__(f"runner {runner_id} has not registered")
        self.runner_id = runner_id


class RunnerNotRetired(Exception):
    """A reinstate targeted a runner that is not retired."""

    def __init__(self, runner_id: str) -> None:
        super().__init__(f"runner {runner_id} is not retired")
        self.runner_id = runner_id


class UnregisteredRedirect(Exception):
    """An IdP bounce named a redirect URI the runner never registered — the open-redirect guard."""

    def __init__(self, runner_id: str) -> None:
        super().__init__(f"runner {runner_id} registered no such redirect_uri")
        self.runner_id = runner_id


class RunnerTokenRefused(Exception):
    """A presented runner bearer token names no runner the hub admits — ``reason`` says why, and
    ``runner_id`` names the runner a revoked or retired token was issued to."""

    def __init__(self, reason: RunnerTokenRefusalReason, *, runner_id: str | None = None) -> None:
        named = "" if runner_id is None else f" for runner {runner_id}"
        super().__init__(f"runner token refused{named}: {reason.value}")
        self.reason = reason
        self.runner_id = runner_id


def refuse_runner_token(
    current: RunnerRegistration | None, *, revoked_for: RunnerRegistration | None
) -> RunnerRegistration:
    """Refuse a presented runner bearer token with :class:`RunnerTokenRefused`; the runner it
    names otherwise. ``current`` is the registration holding the token's hash as its current one;
    ``revoked_for``, read only when none does, is the runner a revoked hash was issued to.

    Retirement outranks revocation, even while the token's hash is still current."""
    if current is not None:
        if current.state() is RunnerState.RETIRED:
            raise RunnerTokenRefused(RunnerTokenRefusalReason.RETIRED, runner_id=current.runner_id)
        return current
    if revoked_for is None:
        raise RunnerTokenRefused(RunnerTokenRefusalReason.UNKNOWN)
    if revoked_for.state() is RunnerState.RETIRED:
        raise RunnerTokenRefused(RunnerTokenRefusalReason.RETIRED, runner_id=revoked_for.runner_id)
    raise RunnerTokenRefused(RunnerTokenRefusalReason.REVOKED, runner_id=revoked_for.runner_id)


class RetiredRunnerGuard:
    """The id-keyed retired-runner refusal — the one domain home for every operation that
    names a runner by id rather than a loaded registration, so each of them refuses a retired
    runner alike."""

    def __init__(self, *, registry: IReadRunnerRegistry) -> None:
        self._registry = registry

    def refuse_if_retired(self, runner_id: str, *, action: str) -> None:
        """Raise :class:`RunnerRetired` when ``runner_id`` names a retired runner. A runner the
        hub never added passes — it has no row, so there is nothing to be retired."""
        if self._registry.is_retired(runner_id):
            raise RunnerRetired(runner_id, action=action)
