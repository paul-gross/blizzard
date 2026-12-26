"""``AuthService`` — mint/resolve/slide sessions, mint collision-free usernames (unit
tier).

Exercised against in-memory fakes of the repository Protocols and the identity unit of
work; the real SQLAlchemy adapters are exercised at component tier
(``tests/component/hub/auth/internal/test_repositories.py``).
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TypedDict, Unpack

import pytest

from tests.support.fake_grants import FakeGrantStore
from winter_fleet.auth_core import Role
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.auth.facts import AuthFactsService
from winter_fleet.hub.auth.hashing import SessionId
from winter_fleet.hub.auth.hub_admins import HubAdminFact
from winter_fleet.hub.auth.identity_transaction import IdentityWrites
from winter_fleet.hub.auth.invitations import IWriteInvitationRepository
from winter_fleet.hub.auth.memberships import MEMBERSHIP_ROLES, Membership, MembershipFact
from winter_fleet.hub.auth.models import (
    AuthFact,
    AuthStateEntry,
    Identity,
    ProviderIdentity,
    Session,
    SuperuserBootstrap,
    User,
)
from winter_fleet.hub.auth.permissions import permissions_for
from winter_fleet.hub.auth.service import PROVIDER_LOGIN_STATE_KIND, AuthService
from winter_fleet.hub.config import AuthConfig
from winter_fleet.hub.domain.kernel.locks import HubLock
from winter_fleet.hub.events.brokers import TenantBrokers
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import StoreScope, TenantId

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_TENANT = TenantId("ten_one")


class _FakeUserRepository:
    def __init__(self) -> None:
        self.by_id: dict[str, User] = {}

    def get(self, user_id: str) -> User | None:
        return self.by_id.get(user_id)

    def get_by_username(self, username: str) -> User | None:
        return next((u for u in self.by_id.values() if u.username == username), None)

    def get_by_email(self, email: str) -> User | None:
        return next((u for u in self.by_id.values() if u.email == email), None)

    def list_by_email_any_case(self, email: str) -> list[User]:
        folded = [u for u in self.by_id.values() if u.email is not None and u.email.lower() == email.lower()]
        return sorted(folded, key=lambda u: u.created_at)

    def username_exists(self, username: str) -> bool:
        return self.get_by_username(username) is not None

    def get_many(self, user_ids: Sequence[str]) -> dict[str, User]:
        return {uid: self.by_id[uid] for uid in user_ids if uid in self.by_id}

    def list_all(self) -> list[User]:
        return sorted(self.by_id.values(), key=lambda u: u.created_at)

    def create(self, user: User) -> None:
        self.by_id[user.user_id] = user


class _FakeIdentityRepository:
    def __init__(self) -> None:
        self.rows: list[Identity] = []

    def get(self, provider_name: str, subject: str) -> Identity | None:
        return next((i for i in self.rows if i.provider_name == provider_name and i.subject == subject), None)

    def list_for_user(self, user_id: str) -> list[Identity]:
        return [i for i in self.rows if i.user_id == user_id]

    def list_for_users(self, user_ids: Sequence[str]) -> dict[str, list[Identity]]:
        grouped: dict[str, list[Identity]] = {}
        for row in self.rows:
            if row.user_id in user_ids:
                grouped.setdefault(row.user_id, []).append(row)
        return grouped

    def distinct_provider_names(self) -> set[str]:
        return {i.provider_name for i in self.rows}

    def link(self, identity: Identity) -> None:
        self.rows.append(identity)

    def update_handle(self, provider_name: str, subject: str, *, handle: str) -> None:
        for i, row in enumerate(self.rows):
            if row.provider_name == provider_name and row.subject == subject:
                self.rows[i] = Identity(
                    provider_name=row.provider_name,
                    subject=row.subject,
                    user_id=row.user_id,
                    handle=handle,
                    created_at=row.created_at,
                )
                return


class _FakeSessionRepository:
    def __init__(self) -> None:
        self.by_hash: dict[str, Session] = {}
        #: Every ``touch`` invocation, for tests asserting a granularity-skipped write.
        self.touch_calls: list[tuple[str, datetime, datetime]] = []

    def get_by_hash(self, id_hash: str) -> Session | None:
        return self.by_hash.get(id_hash)

    def create(self, session: Session) -> None:
        self.by_hash[session.id_hash] = session

    def touch(self, id_hash: str, *, last_seen_at: datetime, expires_at: datetime) -> None:
        self.touch_calls.append((id_hash, last_seen_at, expires_at))
        session = self.by_hash[id_hash]
        self.by_hash[id_hash] = Session(
            id_hash=session.id_hash,
            user_id=session.user_id,
            created_at=session.created_at,
            expires_at=expires_at,
            last_seen_at=last_seen_at,
        )

    def delete(self, id_hash: str) -> None:
        self.by_hash.pop(id_hash, None)


class _FakeAuthStateRepository:
    def __init__(self) -> None:
        self.by_state: dict[str, AuthStateEntry] = {}

    def get(self, state: str) -> AuthStateEntry | None:
        return self.by_state.get(state)

    def create(self, entry: AuthStateEntry) -> None:
        self.by_state[entry.state] = entry

    def consume(self, state: str) -> AuthStateEntry | None:
        return self.by_state.pop(state, None)


class _FakeSuperuserBootstrapRepository:
    def __init__(self) -> None:
        self.row: SuperuserBootstrap | None = None

    def get(self) -> SuperuserBootstrap | None:
        return self.row

    def upsert(self, bootstrap: SuperuserBootstrap) -> None:
        self.row = bootstrap

    def clear(self) -> None:
        self.row = None


class _FakeAuthFactsRepository:
    def __init__(self) -> None:
        self.rows: list[AuthFact] = []

    def list_recent(self, *, limit: int = 50) -> list[AuthFact]:
        return list(reversed(self.rows))[:limit]

    def create(self, fact: AuthFact) -> None:
        self.rows.append(fact)


class _FakeMembershipRepository:
    def __init__(self) -> None:
        self.facts: list[MembershipFact] = []
        self.tenants: list[TenantId] = [_TENANT]

    def _in_force(self) -> dict[tuple[str, str], Role | None]:
        return {(f.tenant_id, f.user_id): f.role for f in self.facts}

    def role_in(self, tenant: TenantId, user_id: str) -> Role | None:
        return self._in_force().get((tenant, user_id))

    def memberships_for(self, user_id: str) -> list[Membership]:
        return [m for m in self._memberships() if m.user_id == user_id]

    def members(self, tenant: TenantId) -> list[Membership]:
        return [m for m in self._memberships() if m.tenant_id == tenant]

    def admin_count(self, tenant: TenantId) -> int:
        return sum(1 for m in self.members(tenant) if m.role is Role.ADMIN)

    def only_tenant(self) -> TenantId | None:
        return self.tenants[0] if len(self.tenants) == 1 else None

    def record(self, fact: MembershipFact) -> None:
        self.facts.append(fact)

    def _memberships(self) -> list[Membership]:
        return [Membership(TenantId(t), u, r) for (t, u), r in self._in_force().items() if r is not None]


class _FakeHubAdminRepository:
    def __init__(self) -> None:
        self.facts: list[HubAdminFact] = []

    def is_hub_admin(self, user_id: str) -> bool:
        return user_id in self.holders()

    def holders(self) -> list[str]:
        return sorted(user_id for user_id, granted in {f.user_id: f.granted for f in self.facts}.items() if granted)

    def record(self, fact: HubAdminFact) -> None:
        self.facts.append(fact)


def _joins_no_tenant(scope: StoreScope) -> ScopedConnections:
    raise AssertionError(
        f"accepting an invitation is the one tenant-owned write, and no test here does; {scope.tenant}"
    )


def _no_invitations(connections: ScopedConnections) -> IWriteInvitationRepository:
    raise AssertionError("accepting an invitation is pinned against a real store, never through these fakes")


class _FakeTransactions:
    """Hands out the same fakes as every unit of work's writes — the fakes commit as they go."""

    def __init__(self, writes: IdentityWrites) -> None:
        self.writes = writes

    @contextmanager
    def begin(self, *, hub: Sequence[HubLock] = ()) -> Generator[IdentityWrites]:
        yield self.writes


class _Identity:
    """The membership and hub administrator fakes one service reads, and what seeds them."""

    def __init__(self, users: _FakeUserRepository) -> None:
        self.users = users
        self.memberships = _FakeMembershipRepository()
        self.hub_admins = _FakeHubAdminRepository()

    def seed(self, user_id: str, username: str, role: Role, *, email: str | None = None) -> User:
        """A user standing for ``role``: ``superuser`` an admin member and hub administrator, ``pending`` neither."""
        user = User(user_id=user_id, username=username, display_name=username, email=email, created_at=_T0)
        self.users.create(user)
        membership = Role.ADMIN if role is Role.SUPERUSER else role
        if membership in MEMBERSHIP_ROLES:
            self.memberships.record(MembershipFact(_TENANT, user_id, membership, _T0, "migration"))
        if role is Role.SUPERUSER:
            self.hub_admins.record(HubAdminFact(user_id, True, _T0, "migration"))
        return user


_IDENTITIES: dict[int, _Identity] = {}


def _identities(service: AuthService) -> _Identity:
    return _IDENTITIES[id(service)]


class _SessionPolicy(TypedDict, total=False):
    touch_granularity: timedelta


def _service(
    clock: FixedClock,
    *,
    idle_ttl: timedelta | Callable[[], timedelta] = AuthConfig().session_idle,
    absolute_max_age: timedelta | Callable[[], timedelta] = AuthConfig().session_max_age,
    **kwargs: Unpack[_SessionPolicy],
) -> tuple[
    AuthService,
    _FakeUserRepository,
    _FakeSessionRepository,
    _FakeIdentityRepository,
    _FakeSuperuserBootstrapRepository,
    AuthFactsService,
]:
    users = _FakeUserRepository()
    identities = _FakeIdentityRepository()
    sessions = _FakeSessionRepository()
    auth_state = _FakeAuthStateRepository()
    superuser_bootstrap = _FakeSuperuserBootstrapRepository()
    facts = _FakeAuthFactsRepository()
    auth_facts = AuthFactsService(facts=facts, clock=clock)
    identity = _Identity(users)
    writes = IdentityWrites(
        users=users,
        identities=identities,
        sessions=sessions,
        memberships=identity.memberships,
        hub_admins=identity.hub_admins,
        bootstrap=superuser_bootstrap,
        auth_facts=facts,
        tenant_connections=_joins_no_tenant,
        grants=FakeGrantStore(),
    )
    service = AuthService(
        users=users,
        identities=identities,
        sessions=sessions,
        auth_state=auth_state,
        clock=clock,
        superuser_bootstrap=superuser_bootstrap,
        auth_facts=auth_facts,
        memberships=identity.memberships,
        hub_admins=identity.hub_admins,
        transactions=_FakeTransactions(writes),
        invitations=_no_invitations,
        reach=TenantBrokers(),
        idle_ttl=idle_ttl if callable(idle_ttl) else lambda: idle_ttl,
        absolute_max_age=absolute_max_age if callable(absolute_max_age) else lambda: absolute_max_age,
        **kwargs,
    )
    _IDENTITIES[id(service)] = identity
    return service, users, sessions, identities, superuser_bootstrap, auth_facts


def _user(user_id: str = "usr_1") -> User:
    return User(user_id=user_id, username="ada", display_name="Ada", email=None, created_at=_T0)


# --- mint_session -------------------------------------------------------------


def test_mint_session_stores_only_the_hash_never_the_plaintext() -> None:
    clock = FixedClock(_T0)
    service, _, sessions, _ident, _, _ = _service(clock)
    user = _user()

    plaintext, session = service.mint_session(user)

    assert session.id_hash == SessionId(plaintext).hash
    assert session.id_hash != plaintext
    assert sessions.by_hash[session.id_hash] is session


def test_mint_session_sets_expiry_from_idle_ttl() -> None:
    clock = FixedClock(_T0)
    idle_ttl = timedelta(hours=2)
    service, _, _, _ident, _, _ = _service(clock, idle_ttl=idle_ttl)
    _, session = service.mint_session(_user())
    assert session.expires_at == _T0 + idle_ttl


# --- touch_session --------------------------------------------------------


def test_touch_session_resolves_the_owning_user_and_expands_permissions() -> None:
    clock = FixedClock(_T0)
    service, _, _, _ident, _, _ = _service(clock)
    user = _identities(service).seed("usr_1", "ada", Role.ADMIN)
    _, session = service.mint_session(user)

    identity = service.touch_session(session, tenant=_TENANT)

    assert identity is not None
    assert identity.user_id == user.user_id
    assert identity.username == "ada"
    assert identity.tenant == _TENANT
    assert identity.role is Role.ADMIN
    assert identity.hub_admin is False
    assert identity.permissions == permissions_for(Role.ADMIN, False)


def test_touch_session_resolves_a_hub_administrator_with_the_hub_permissions() -> None:
    clock = FixedClock(_T0)
    service, _, _, _ident, _, _ = _service(clock)
    user = _identities(service).seed("usr_1", "ada", Role.SUPERUSER)
    _, session = service.mint_session(user)

    identity = service.touch_session(session, tenant=_TENANT)

    assert identity is not None
    assert (identity.role, identity.hub_admin) == (Role.ADMIN, True)
    assert identity.permissions == permissions_for(Role.ADMIN, True)


def test_touch_session_resolves_no_role_for_a_user_with_no_membership() -> None:
    clock = FixedClock(_T0)
    service, _, _, _ident, _, _ = _service(clock)
    user = _identities(service).seed("usr_1", "ada", Role.PENDING)
    _, session = service.mint_session(user)

    identity = service.touch_session(session, tenant=_TENANT)

    assert identity is not None
    assert (identity.role, identity.hub_admin, identity.permissions) == (None, False, frozenset())


def test_touch_session_slides_expiry_forward() -> None:
    clock = FixedClock(_T0)
    idle_ttl = timedelta(hours=1)
    service, users, sessions, _ident, _, _ = _service(clock, idle_ttl=idle_ttl)
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)
    first_expiry = session.expires_at

    clock.advance(timedelta(minutes=30))
    identity = service.touch_session(session, tenant=_TENANT)
    assert identity is not None

    slid = sessions.by_hash[session.id_hash]
    assert slid.expires_at > first_expiry
    assert slid.last_seen_at == clock.now()


def test_touch_session_skips_the_write_when_the_slide_is_under_touch_granularity() -> None:
    clock = FixedClock(_T0)
    service, users, sessions, _ident, _, _ = _service(clock, idle_ttl=timedelta(hours=1))
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)

    clock.advance(timedelta(minutes=4))  # under the default 5-minute touch_granularity
    identity = service.touch_session(session, tenant=_TENANT)

    assert identity is not None
    assert sessions.touch_calls == []


def test_touch_session_writes_once_the_slide_reaches_touch_granularity() -> None:
    clock = FixedClock(_T0)
    service, users, sessions, _ident, _, _ = _service(clock, idle_ttl=timedelta(hours=1))
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)

    clock.advance(timedelta(minutes=5))  # exactly the default touch_granularity
    identity = service.touch_session(session, tenant=_TENANT)

    assert identity is not None
    assert len(sessions.touch_calls) == 1
    _, _, expires_at = sessions.touch_calls[0]
    assert expires_at == clock.now() + timedelta(hours=1)


def test_touch_session_honors_a_constructor_overridden_touch_granularity() -> None:
    clock = FixedClock(_T0)
    service, users, sessions, _ident, _, _ = _service(
        clock, idle_ttl=timedelta(hours=1), touch_granularity=timedelta(minutes=1)
    )
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)

    clock.advance(timedelta(minutes=1))
    identity = service.touch_session(session, tenant=_TENANT)

    assert identity is not None
    assert len(sessions.touch_calls) == 1


def test_touch_session_returns_none_once_idle_expired() -> None:
    clock = FixedClock(_T0)
    idle_ttl = timedelta(hours=1)
    service, users, _, _ident, _, _ = _service(clock, idle_ttl=idle_ttl)
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)

    clock.advance(timedelta(hours=2))
    assert service.touch_session(session, tenant=_TENANT) is None


def test_touch_session_reads_the_session_lengths_live() -> None:
    """A shortened idle or max-age setting refuses a session slid under the longer one, with no rebuild."""
    clock = FixedClock(_T0)
    lengths = {"idle": timedelta(hours=24), "max": timedelta(days=30)}
    service, users, sessions, _ident, _, _ = _service(
        clock, idle_ttl=lambda: lengths["idle"], absolute_max_age=lambda: lengths["max"]
    )
    user = _user()
    users.create(user)
    _, minted = service.mint_session(user)
    clock.advance(timedelta(hours=2))
    assert service.touch_session(minted, tenant=_TENANT) is not None
    slid = sessions.by_hash[minted.id_hash]

    lengths["max"] = timedelta(hours=1)
    assert service.touch_session(slid, tenant=_TENANT) is None

    lengths["idle"], lengths["max"] = timedelta(hours=1), timedelta(days=30)
    clock.advance(timedelta(minutes=59))
    assert service.touch_session(slid, tenant=_TENANT) is not None
    clock.advance(timedelta(minutes=1))
    assert service.touch_session(slid, tenant=_TENANT) is None


def test_an_idle_window_under_the_touch_granularity_keeps_an_active_session_alive() -> None:
    clock = FixedClock(_T0)
    service, users, sessions, _ident, _, _ = _service(clock, idle_ttl=timedelta(minutes=2))
    user = _user()
    users.create(user)
    _, minted = service.mint_session(user)

    for _ in range(10):
        clock.advance(timedelta(seconds=30))
        assert service.touch_session(sessions.by_hash[minted.id_hash], tenant=_TENANT) is not None


def test_touch_session_returns_none_past_absolute_max_age_even_if_recently_touched() -> None:
    """A session cannot outlive its absolute cap no matter how often it slides;
    re-fetches the freshly-slid row via ``get_by_hash`` before each call."""
    clock = FixedClock(_T0)
    service, users, sessions, _ident, _, _ = _service(
        clock, idle_ttl=timedelta(hours=1), absolute_max_age=timedelta(hours=3)
    )
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)

    # Slide twice within the idle window, each time resetting last_seen — but the
    # absolute cap is measured from `created_at`, not `last_seen_at`.
    clock.advance(timedelta(minutes=50))
    assert service.touch_session(session, tenant=_TENANT) is not None
    session = sessions.get_by_hash(session.id_hash)
    assert session is not None
    clock.advance(timedelta(minutes=50))
    assert service.touch_session(session, tenant=_TENANT) is not None
    session = sessions.get_by_hash(session.id_hash)
    assert session is not None
    clock.advance(timedelta(minutes=61))  # now 3h01m past created_at
    assert service.touch_session(session, tenant=_TENANT) is None


def test_touch_session_keeps_advancing_last_seen_once_the_expiry_slide_saturates() -> None:
    """Once the idle slide's target outruns the absolute cap, ``expires_at`` stops
    moving — the touch-granularity gate must not key off that frozen delta, or
    ``last_seen_at`` would freeze with it while the session is still very much live."""
    clock = FixedClock(_T0)
    service, users, sessions, _ident, _, _ = _service(
        clock, idle_ttl=timedelta(hours=2), absolute_max_age=timedelta(hours=3)
    )
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)

    clock.advance(timedelta(hours=1, minutes=30))  # past the 1h saturation threshold
    assert service.touch_session(session, tenant=_TENANT) is not None
    session = sessions.get_by_hash(session.id_hash)
    assert session is not None
    saturated_expiry = session.expires_at
    assert saturated_expiry == _T0 + timedelta(hours=3)

    clock.advance(timedelta(minutes=10))  # well past touch_granularity, expiry target unchanged
    assert service.touch_session(session, tenant=_TENANT) is not None
    resolved = sessions.get_by_hash(session.id_hash)

    assert resolved is not None
    assert resolved.expires_at == saturated_expiry
    assert resolved.last_seen_at == clock.now()


def test_touch_session_returns_none_when_the_user_no_longer_exists() -> None:
    """A session outliving its user (deleted between mint and resolve) resolves to
    nothing rather than raising."""
    clock = FixedClock(_T0)
    service, users, _, _ident, _, _ = _service(clock)
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)
    del users.by_id[user.user_id]

    assert service.touch_session(session, tenant=_TENANT) is None


# --- revoke -----------------------------------------------------------------


def test_revoke_deletes_the_session_row() -> None:
    clock = FixedClock(_T0)
    service, users, sessions, _ident, _, _ = _service(clock)
    user = _user()
    users.create(user)
    _, session = service.mint_session(user)

    service.revoke(session)

    # Mirrors the edge's own read-then-resolve shape (src/winter_fleet/hub/api/auth_session.py).
    assert sessions.get_by_hash(session.id_hash) is None


# --- mint_username ------------------------------------------------------------


def test_mint_username_slugifies_the_handle() -> None:
    clock = FixedClock(_T0)
    service, _, _, _ident, _, _ = _service(clock)
    assert service.mint_username("Ada Lovelace") == "ada-lovelace"


def test_mint_username_appends_a_numeric_suffix_on_collision() -> None:
    clock = FixedClock(_T0)
    service, users, _, _ident, _, _ = _service(clock)
    users.create(_user(user_id="usr_1"))  # username "ada"
    assert service.mint_username("ada") == "ada-2"


def test_mint_username_suffix_climbs_past_multiple_collisions() -> None:
    clock = FixedClock(_T0)
    service, users, _, _ident, _, _ = _service(clock)
    users.create(User(user_id="usr_1", username="ada", display_name="Ada", email=None, created_at=_T0))
    users.create(User(user_id="usr_2", username="ada-2", display_name="Ada", email=None, created_at=_T0))
    assert service.mint_username("ada") == "ada-3"


def test_mint_username_falls_back_to_user_for_an_all_symbol_handle() -> None:
    clock = FixedClock(_T0)
    service, _, _, _ident, _, _ = _service(clock)
    assert service.mint_username("###") == "user"


# --- link_or_mint -------------------------------------------------


def _provider_identity(
    *,
    subject: str = "gh-1",
    handle: str = "ada",
    email: str | None = "ada@example.com",
    verified: bool = True,
    authoritative: bool = True,
) -> ProviderIdentity:
    return ProviderIdentity(
        subject=subject, handle=handle, email=email, email_verified=verified, emails_authoritative=authoritative
    )


def _signed_in(service: AuthService, identity: ProviderIdentity, *, provider_name: str = "github") -> User:
    user = service.link_or_mint(identity, provider_name=provider_name)
    assert user is not None, f"{identity.handle!r} was refused"
    return user


def _known_ada(service: AuthService, identities: _FakeIdentityRepository, *, linked: bool = True) -> User:
    """Ada as the hub already knows her: a contributor with a verified email, her GitHub identity linked unless
    ``linked`` is false."""
    ada = _identities(service).seed("usr_ada", "ada", Role.CONTRIBUTOR, email="ada@example.com")
    if linked:
        identities.link(Identity("github", "gh-1", ada.user_id, "ada", _T0))
    return ada


@pytest.mark.parametrize("verified", [True, False], ids=["verified-email", "unverified-email"])
def test_link_or_mint_admits_no_one_the_hub_does_not_know_and_writes_nothing(verified: bool) -> None:
    clock = FixedClock(_T0)
    service, users, sessions, identities, _, auth_facts = _service(clock)

    refused = service.link_or_mint(_provider_identity(verified=verified), provider_name="github")

    assert refused is None
    assert users.by_id == {}
    assert identities.get("github", "gh-1") is None
    assert sessions.by_hash == {}
    assert _identities(service).memberships.facts == []
    assert auth_facts.list_recent() == []


def test_link_or_mint_subject_mapping_wins_on_a_later_login() -> None:
    """An existing ``(provider, subject)`` always resolves its own user — never
    re-mints, never re-merges by email."""
    clock = FixedClock(_T0)
    service, _, _, identities, _, _ = _service(clock)
    ada = _known_ada(service, identities)

    again = _signed_in(service, _provider_identity(email="different@example.com"))

    assert again == ada
    assert _identities(service).memberships.role_in(_TENANT, ada.user_id) is Role.CONTRIBUTOR


def test_link_or_mint_refreshes_the_handle_on_a_provider_side_rename() -> None:
    """A handle rename never re-mints a user — "subject mapping wins" applies to the
    handle too."""
    clock = FixedClock(_T0)
    service, _, _, identities, _, _ = _service(clock)
    ada = _known_ada(service, identities)

    renamed = _signed_in(service, _provider_identity(handle="ada-lovelace"))

    assert renamed.user_id == ada.user_id
    link = identities.get("github", "gh-1")
    assert link is not None
    assert link.handle == "ada-lovelace"


@pytest.mark.parametrize("authoritative", [True, False], ids=["authoritative", "not-authoritative"])
def test_link_or_mint_attaches_a_new_identity_to_the_same_email_only_from_an_authoritative_provider(
    authoritative: bool,
) -> None:
    """A new identity whose verified email is a known person's lands on that user — one ``users`` row, an
    ``identities`` row per provider — when its provider vouches for the address. From a provider that does not, it is
    a stranger: refused, linked to no one, nothing written."""
    clock = FixedClock(_T0)
    service, users, sessions, identities, _, auth_facts = _service(clock)
    ada = _known_ada(service, identities, linked=False)
    first = _signed_in(service, _provider_identity(subject="gh-1", handle="ada"))

    second = service.link_or_mint(
        _provider_identity(subject="oidc-1", handle="ada.lovelace", authoritative=authoritative),
        provider_name="oidc-co",
    )

    assert first == ada
    assert second == (ada if authoritative else None)
    assert len(users.by_id) == 1
    linked = {"github", "oidc-co"} if authoritative else {"github"}
    assert {i.provider_name for i in identities.list_for_user(ada.user_id)} == linked
    assert sessions.by_hash == {}
    assert _identities(service).hub_admins.facts == []
    assert auth_facts.list_recent() == []


def test_link_or_mint_never_merges_an_unverified_email_even_when_it_matches() -> None:
    """An unverified email never merges — a second identity reporting a known person's address unverified is a
    stranger, admitted nowhere and linked to no one."""
    clock = FixedClock(_T0)
    service, users, _, identities, _, _ = _service(clock)
    ada = _known_ada(service, identities)

    refused = service.link_or_mint(_provider_identity(subject="oidc-1", verified=False), provider_name="oidc-co")

    assert refused is None
    assert len(users.by_id) == 1
    assert [i.provider_name for i in identities.list_for_user(ada.user_id)] == ["github"]


# --- state -------------------------------------------------------------


def test_start_state_then_consume_state_round_trips() -> None:
    clock = FixedClock(_T0)
    service, _, _, _, _, _ = _service(clock)

    state = service.start_state(kind=PROVIDER_LOGIN_STATE_KIND, provider_name="github", return_to="/board")
    entry = service.consume_state(state)

    assert entry is not None
    assert entry.provider_name == "github"
    assert entry.return_to == "/board"
    assert entry.kind == PROVIDER_LOGIN_STATE_KIND


def test_consume_state_is_single_use() -> None:
    clock = FixedClock(_T0)
    service, _, _, _, _, _ = _service(clock)
    state = service.start_state(kind=PROVIDER_LOGIN_STATE_KIND, provider_name="github", return_to="/")

    assert service.consume_state(state) is not None
    assert service.consume_state(state) is None


def test_consume_state_rejects_an_unknown_state() -> None:
    clock = FixedClock(_T0)
    service, _, _, _, _, _ = _service(clock)
    assert service.consume_state("never-minted") is None


def test_consume_state_rejects_an_expired_state() -> None:
    clock = FixedClock(_T0)
    service, _, _, _, _, _ = _service(clock)
    state = service.start_state(
        kind=PROVIDER_LOGIN_STATE_KIND, provider_name="github", return_to="/", ttl=timedelta(minutes=10)
    )

    clock.advance(timedelta(minutes=11))

    assert service.consume_state(state) is None


# --- superuser bootstrap --------------------------------------------------


def test_record_and_get_superuser_bootstrap_round_trips() -> None:
    clock = FixedClock(_T0)
    service, _, _, _, _, _ = _service(clock)

    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id=None)
    bootstrap = service.get_superuser_bootstrap()

    assert bootstrap is not None
    assert bootstrap.email == "alice@example.com"
    assert bootstrap.claimed_user_id is None
    assert bootstrap.updated_at == _T0


@pytest.mark.parametrize("claimed_user_id", [None, "usr_alice"], ids=["unclaimed", "claimed"])
def test_cancelling_the_superuser_bootstrap_removes_only_an_unclaimed_row(claimed_user_id: str | None) -> None:
    service, _, _, _, superuser_bootstrap, _ = _service(FixedClock(_T0))
    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id=claimed_user_id)

    service.cancel_unclaimed_superuser_bootstrap()

    kept = SuperuserBootstrap(email="alice@example.com", claimed_user_id=claimed_user_id, updated_at=_T0)
    assert superuser_bootstrap.get() == (None if claimed_user_id is None else kept)


def _alice() -> ProviderIdentity:
    return _provider_identity(subject="gh-alice", handle="alice", email="alice@example.com", verified=True)


@pytest.mark.parametrize(
    "signing_in",
    [
        pytest.param(_alice(), id="target-is-the-primary-address"),
        pytest.param(
            ProviderIdentity(
                subject="gh-alice",
                handle="alice",
                email="alice@work.example",
                email_verified=True,
                verified_emails=("alice@work.example", "alice@example.com"),
                emails_authoritative=True,
            ),
            id="target-is-another-verified-address",
        ),
    ],
)
def test_the_first_claim_makes_a_hub_administrator_and_the_first_tenants_admin(signing_in: ProviderIdentity) -> None:
    """With one tenant and no admin in it, the claim — by a sign-in whose provider vouches for the target as any of
    its verified addresses — grants the hub administrator role and an ``admin`` membership, both ``bootstrap``,
    recording the membership's ``user_role_changed``."""
    clock = FixedClock(_T0)
    service, _, _, _, superuser_bootstrap, auth_facts = _service(clock)
    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id=None)

    user = _signed_in(service, signing_in)

    seeded = _identities(service)
    assert seeded.hub_admins.facts == [HubAdminFact(user.user_id, True, _T0, "bootstrap")]
    assert seeded.memberships.facts == [MembershipFact(_TENANT, user.user_id, Role.ADMIN, _T0, "bootstrap")]
    bootstrap = superuser_bootstrap.get()
    assert bootstrap is not None
    assert bootstrap.claimed_user_id == user.user_id
    [fact] = auth_facts.list_recent()
    assert (fact.kind, fact.actor, fact.detail) == ("user_role_changed", "system", f"none -> admin in {_TENANT}")


@pytest.mark.parametrize("second_tenant", [False, True], ids=["tenant-has-an-admin", "two-tenants"])
def test_the_claim_grants_no_membership_once_a_tenant_has_an_admin_or_a_second_exists(second_tenant: bool) -> None:
    clock = FixedClock(_T0)
    service, _, _, _, _, _ = _service(clock)
    seeded = _identities(service)
    if second_tenant:
        seeded.memberships.tenants = [_TENANT, TenantId("ten_two")]
    else:
        seeded.seed("usr_admin", "admin", Role.ADMIN)
    before = list(seeded.memberships.facts)
    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id=None)

    user = _signed_in(service, _alice())

    assert seeded.hub_admins.holders() == [user.user_id]
    assert seeded.memberships.facts == before


@pytest.mark.parametrize(
    ("provider_name", "signing_in", "claims"),
    [
        pytest.param("github", _alice(), True, id="authoritative-identity-vouching-for-the-address"),
        pytest.param(
            "github",
            ProviderIdentity(
                subject="gh-alice",
                handle="alice",
                email="alice@work.example",
                email_verified=True,
                verified_emails=("alice@work.example", "alice@example.com"),
                emails_authoritative=True,
            ),
            True,
            id="authoritative-identity-vouching-for-it-as-another-verified-address",
        ),
        pytest.param(
            "oidc-co",
            ProviderIdentity(
                subject="oidc-alice",
                handle="alice",
                email="alice@example.com",
                email_verified=True,
                verified_emails=("alice@example.com",),
            ),
            False,
            id="identity-from-a-provider-that-is-not-authoritative",
        ),
        pytest.param(
            "github",
            _provider_identity(subject="gh-alice", handle="alice", email="alice@home.example"),
            False,
            id="only-the-accounts-stored-email-matches",
        ),
    ],
)
def test_a_returning_user_claims_a_newly_configured_target_only_through_an_identity_vouching_for_it(
    provider_name: str, signing_in: ProviderIdentity, claims: bool
) -> None:
    """A user who already exists claims the target when they sign in through an identity whose provider vouches for
    the address — as its primary or another verified address — keeping their membership; the address the account
    holds never claims by itself."""
    clock = FixedClock(_T0)
    service, _, _, identities, superuser_bootstrap, _ = _service(clock)
    seeded = _identities(service)
    seeded.seed("usr_admin", "admin", Role.ADMIN)
    alice = seeded.seed("usr_alice", "alice", Role.GUEST, email="alice@example.com")
    identities.link(Identity("github", "gh-alice", alice.user_id, "alice", _T0))
    identities.link(Identity("oidc-co", "oidc-alice", alice.user_id, "alice", _T0))
    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id=None)

    user = _signed_in(service, signing_in, provider_name=provider_name)

    assert user == alice
    assert seeded.hub_admins.holders() == ([alice.user_id] if claims else [])
    assert seeded.memberships.role_in(_TENANT, alice.user_id) is Role.GUEST
    bootstrap = superuser_bootstrap.get()
    assert bootstrap is not None
    assert bootstrap.claimed_user_id == (alice.user_id if claims else None)


@pytest.mark.parametrize(
    ("verified", "authoritative"),
    [(False, True), (True, False)],
    ids=["unverified-email", "provider-not-authoritative"],
)
def test_the_superuser_target_is_admitted_only_on_an_email_its_provider_vouches_for(
    verified: bool, authoritative: bool
) -> None:
    """The configured ``auth.superuser`` is the one stranger a sign-in admits without an invitation — and only when
    the provider verified the address and is authoritative for the addresses it reports."""
    clock = FixedClock(_T0)
    service, users, sessions, identities, superuser_bootstrap, auth_facts = _service(clock)
    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id=None)

    refused = service.link_or_mint(
        _provider_identity(
            subject="oidc-alice", email="alice@example.com", verified=verified, authoritative=authoritative
        ),
        provider_name="oidc-co",
    )

    assert refused is None
    assert users.by_id == {}
    assert identities.get("oidc-co", "oidc-alice") is None
    assert sessions.by_hash == {}
    assert _identities(service).hub_admins.facts == []
    assert auth_facts.list_recent() == []
    bootstrap = superuser_bootstrap.get()
    assert bootstrap is not None
    assert bootstrap.claimed_user_id is None


def test_link_or_mint_does_not_claim_a_bootstrap_target_for_a_different_email() -> None:
    clock = FixedClock(_T0)
    service, _, _, _, superuser_bootstrap, _ = _service(clock)
    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id=None)

    refused = service.link_or_mint(_provider_identity(email="bob@example.com"), provider_name="github")

    assert refused is None

    assert _identities(service).hub_admins.facts == []
    bootstrap = superuser_bootstrap.get()
    assert bootstrap is not None
    assert bootstrap.claimed_user_id is None


def test_link_or_mint_does_not_reclaim_an_already_claimed_bootstrap_target() -> None:
    clock = FixedClock(_T0)
    service, _, _, _, superuser_bootstrap, _ = _service(clock)
    service.record_superuser_bootstrap(email="alice@example.com", claimed_user_id="usr_already")

    refused = service.link_or_mint(
        _provider_identity(subject="gh-alice-2", email="alice@example.com"), provider_name="github"
    )

    assert refused is None

    assert _identities(service).hub_admins.facts == []
    assert _identities(service).memberships.facts == []
    bootstrap = superuser_bootstrap.get()
    assert bootstrap is not None
    assert bootstrap.claimed_user_id == "usr_already"
