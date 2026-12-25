"""The identity domain's value objects — ``User``, ``Identity``, ``Session``,
``ResolvedIdentity``.

``Role`` is imported from :mod:`winter_fleet.auth_core` and ``Permission`` from
:mod:`winter_fleet.hub.auth.permissions`; this module's only job is the hub-local *identity* shapes they attach to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.auth.permissions import HUB_PERMISSIONS
from winter_fleet.hub.auth.reach import EMPTY_REACH, Principal, Reach
from winter_fleet.hub.auth.reach import Session as Via
from winter_fleet.hub.tenancy import TenantId


@domain_model
@dataclass(frozen=True)
class User:
    """A hub-local account row. What the user may do lives in their memberships and the hub
    administrator facts, never on the account."""

    user_id: str
    username: str
    display_name: str
    email: str | None
    created_at: datetime


@domain_model
@dataclass(frozen=True)
class Identity:
    """One linked provider identity — ``(provider_name, subject)`` uniquely names it."""

    provider_name: str
    subject: str
    user_id: str
    handle: str
    created_at: datetime


@domain_model
@dataclass(frozen=True)
class Session:
    """A resolved session row — ``id_hash`` is the sha256 hex digest of the plaintext
    session id; the plaintext itself is never stored (mirrors
    ``runner_registrations.token_hash``)."""

    id_hash: str
    user_id: str
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime

    def expired(self, now: datetime, *, idle_ttl: timedelta, absolute_max_age: timedelta) -> bool:
        """Whether the session is idle-expired at ``now`` — past its stored expiry, or idle for ``idle_ttl`` since its
        last touch — or past its absolute maximum age. Judging idleness against ``idle_ttl`` too lets a shortened
        idle window refuse a session whose stored expiry a longer window slid."""
        return (
            self.expires_at <= now or now - self.last_seen_at >= idle_ttl or now - self.created_at >= absolute_max_age
        )

    def touch_due(self, now: datetime, *, touch_granularity: timedelta) -> bool:
        """Whether enough time has passed since ``last_seen_at`` to record a touch. Elapsed time, not the expiry
        slide: the slide saturates at the absolute maximum age while the session is still live, which would freeze
        that delta at zero."""
        return now - self.last_seen_at >= touch_granularity

    def slid_expiry(self, now: datetime, *, idle_ttl: timedelta, absolute_max_age: timedelta) -> datetime:
        """The expiry a touch at ``now`` slides to: a further idle window, capped at the absolute maximum age."""
        return min(self.created_at + absolute_max_age, now + idle_ttl)


@domain_model
@dataclass(frozen=True)
class ProviderIdentity:
    """What a provider conformer resolves a code exchange to. Lives here,
    not under ``hub/auth/oauth/``, so the dependency arrow points from the adapter
    subpackage into the domain, never the reverse (``bzh:dependency-inversion``)."""

    subject: str
    handle: str
    #: The account's primary address — the one a new user's row keeps and the email-merge rule
    #: matches on, each only when verified and ``emails_authoritative``.
    email: str | None
    email_verified: bool
    #: Every address the provider reports as verified on the account, the primary among them —
    #: the addresses an invitation admits and the ``auth.superuser`` claim compares, each only
    #: when ``emails_authoritative``.
    verified_emails: tuple[str, ...] = ()
    #: Whether the provider vouches for every address it reports as verified — only then may
    #: one of them admit the account through an email invitation, link it to the user holding
    #: that address, or claim ``auth.superuser``. A provider that cannot say (a client's own
    #: directory, say) reports ``False``, and signs in only identities already linked to a
    #: user.
    emails_authoritative: bool = False


@domain_model
@dataclass(frozen=True)
class AuthStateEntry:
    """A single-use ``state`` row — the anti-CSRF/replay token round-tripped
    through a provider redirect. ``provider_name`` cross-checks the callback's own
    ``{name}`` path segment, so a state minted for one provider cannot be replayed
    against another's callback."""

    state: str
    kind: str
    provider_name: str
    return_to: str
    code_challenge: str | None
    created_at: datetime
    expires_at: datetime
    #: The user this row mints a session for — ``kind="cli_login"`` rows only.
    user_id: str | None = None
    #: The sha256 hex of the invitation token a provider sign-in was started with — ``provider_login`` rows started
    #: through an invitation link only.
    invitation_token_hash: str | None = None


@domain_model
@dataclass(frozen=True)
class AuthFact:
    """One append-only row in ``auth_facts`` — the non-chunk-scoped
    security/audit event log (``bzh:facts-not-status``). ``actor`` is who/what triggered
    the event (a client IP for an unauthenticated failure); ``subject`` is what it concerns
    (a provider name); ``detail`` is free-form structured context."""

    kind: str
    actor: str
    subject: str
    detail: str
    recorded_at: datetime


@domain_model
@dataclass(frozen=True)
class SuperuserBootstrap:
    """The singleton row tracking the currently configured ``auth.superuser`` bootstrap
    target (see ``src/winter_fleet/hub/auth/bootstrap.py``). ``claimed_user_id`` is ``None``
    while no verified user has matched ``email`` yet."""

    email: str
    claimed_user_id: str | None
    updated_at: datetime


@domain_model
@dataclass(frozen=True)
class ResolvedIdentity:
    """The request principal a human-plane edge resolves to, never a bare ``User``. It carries the
    expanded permission set (computed once, by :func:`winter_fleet.hub.auth.permissions.permissions_for`) and
    ``display_name`` so no call site re-expands the role or re-reads the user row. ``role`` is the
    membership's role in ``tenant`` (``None`` without one); ``tenant`` is ``None`` only on hub-level
    routes."""

    user_id: str
    username: str
    display_name: str
    tenant: TenantId | None
    role: Role | None
    permissions: frozenset[Permission]
    hub_admin: bool
    #: What the person's grants in ``tenant`` reach; empty without a membership there or on a hub-level route.
    #: ``permissions`` holds its tenant-wide part, so every gate comparing ``permissions`` reads that part.
    reach: Reach = EMPTY_REACH

    def principal(self) -> Principal:
        """The person as the principal of a signed-in request: come by session, acting as no automation identity."""
        return Principal(
            user_id=self.user_id,
            via=Via(),
            identity=None,
            reach=self.reach,
            hub_permissions=self.permissions & HUB_PERMISSIONS,
        )


def wire_role(role: Role | None, *, hub_admin: bool) -> Role:
    """The single role a client is shown for a principal: ``superuser`` for a hub administrator,
    else the membership's role, else ``pending`` for no membership at all."""
    if hub_admin:
        return Role.SUPERUSER
    return role if role is not None else Role.PENDING
