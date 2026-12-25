"""Every path that writes a membership also writes its grant: the census (``tests/support/membership_write_census.py``)
finds each one under ``src/winter_fleet`` and fails one that writes no grant; and the one way a membership is written,
``record_membership``, grants its role across the tenant or revokes every grant the person holds."""

from __future__ import annotations

from datetime import UTC, datetime
from textwrap import dedent

import pytest

from tests.support.fake_grants import FakeGrantStore, builtin_role_id
from tests.support.membership_write_census import MembershipPath, census, membership_paths
from winter_fleet.auth_core import Role
from winter_fleet.hub.auth.grants import GrantFact
from winter_fleet.hub.auth.identity_transaction import IdentityWrites
from winter_fleet.hub.auth.memberships import MembershipFact, record_membership
from winter_fleet.hub.auth.reach import TENANT
from winter_fleet.hub.tenancy import TenantId

_T = TenantId("ten_a")
_AT = datetime(2026, 12, 1, tzinfo=UTC)

#: Every path that writes a membership today.
_PATHS = {
    "hub/auth/memberships.py:record_membership",
    "hub/auth/memberships.py:TenantMembers.change",
    "hub/auth/service.py:AuthService._grant",
    "hub/auth/service.py:AuthService._claim_superuser",
    "hub/store/internal/tenant_admin_store.py:_TenantCreation.grant_admin",
}


def test_every_path_that_writes_a_membership_writes_its_grant() -> None:
    paths = census()

    assert {p.where for p in paths} == _PATHS
    assert [p.where for p in paths if not p.writes_grant] == []


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            """
            def admit(writes, fact):
                writes.memberships.record(fact)
            """,
            id="repository-record",
        ),
        pytest.param(
            """
            class Seeder:
                def seed(self, conn, tenant):
                    conn.execute(insert(s.membership_facts).values(tenant_id=tenant))
            """,
            id="raw-insert",
        ),
        pytest.param(
            """
            def admit(writes, fact):
                writes.memberships.record(fact)
                writes.grants(fact.tenant_id).builtin_role_id(fact.role)
            """,
            id="reads-a-grant-but-writes-none",
        ),
        pytest.param(
            """
            def seed(conn):
                f_ = s.membership_facts
                conn.execute(insert(f_).values(role="guest"))
            """,
            id="table-alias",
        ),
        pytest.param(
            """
            def seed(conn):
                conn.execute(s.membership_facts.insert().values(role="guest"))
            """,
            id="table-insert-method",
        ),
        pytest.param(
            """
            def admit(w, x):
                repo = w.memberships
                repo.record(x)
            """,
            id="repository-alias",
        ),
        pytest.param(
            """
            def admit(c, x):
                MembershipRepository(c).record(x)
            """,
            id="repository-built-in-place",
        ),
        pytest.param(
            """
            def admit(repo: IWriteMembershipRepository, x):
                repo.record(x)
            """,
            id="typed-parameter",
        ),
        pytest.param(
            """
            def admit(make, x):
                repo: MembershipRepository = make()
                repo.record(x)
            """,
            id="annotated-local",
        ),
        pytest.param(
            """
            class Admitter:
                def __init__(self, repo: IWriteMembershipRepository) -> None:
                    self._repo = repo

                def admit(self, x):
                    self._repo.record(x)
            """,
            id="typed-self-attribute",
        ),
        pytest.param(
            """
            def admit(w, x):
                self_record = w.memberships.record
                self_record(x)
            """,
            id="bound-record-method",
        ),
        pytest.param(
            """
            def seed(conn):
                conn.execute(text("INSERT INTO membership_facts (tenant_id) VALUES ('t')"))
            """,
            id="raw-sql-text",
        ),
        pytest.param(
            """
            def admit(writes, fact, grant, sure):
                writes.memberships.record(fact)
                if sure:
                    writes.grants(fact.tenant_id).record(grant)
            """,
            id="grants-on-one-branch-only",
        ),
    ],
)
def test_the_census_fails_a_path_that_writes_no_grant(source: str) -> None:
    paths = membership_paths(dedent(source), "hub/added.py")

    assert paths and not any(path.writes_grant for path in paths)


def test_a_module_level_alias_of_the_table_is_a_path_of_its_own() -> None:
    paths = membership_paths("_facts = s.membership_facts\n", "hub/added.py")

    assert paths == [MembershipPath("hub/added.py:<module>", False)]


@pytest.mark.parametrize(
    "source",
    [
        """
        def admit(writes, fact):
            record_membership(writes, fact)
        """,
        """
        def admit(writes, fact, grant):
            writes.memberships.record(fact)
            writes.grants(fact.tenant_id).record(grant)
        """,
        """
        def admit(writes, fact, grant, sure):
            if sure:
                writes.memberships.record(fact)
                writes.grants(fact.tenant_id).record(grant)
        """,
        """
        def admit(writes, fact, grant, sure):
            writes.memberships.record(fact)
            if sure:
                writes.grants(fact.tenant_id).record(grant)
            else:
                writes.grants(fact.tenant_id).revoke_all(fact.user_id)
        """,
    ],
)
def test_the_census_passes_a_path_that_writes_its_grant(source: str) -> None:
    [path] = membership_paths(dedent(source), "hub/added.py")

    assert path.writes_grant


class _Memberships:
    def __init__(self) -> None:
        self.facts: list[MembershipFact] = []

    def record(self, fact: MembershipFact) -> None:
        self.facts.append(fact)


def _writes(memberships: _Memberships, grants: FakeGrantStore) -> IdentityWrites:
    unused = object()
    return IdentityWrites(
        users=unused,  # pyright: ignore[reportArgumentType]  # record_membership touches only memberships and grants.
        identities=unused,  # pyright: ignore[reportArgumentType]
        sessions=unused,  # pyright: ignore[reportArgumentType]
        memberships=memberships,  # pyright: ignore[reportArgumentType]  # only record is called.
        hub_admins=unused,  # pyright: ignore[reportArgumentType]
        bootstrap=unused,  # pyright: ignore[reportArgumentType]
        auth_facts=unused,  # pyright: ignore[reportArgumentType]
        tenant_connections=unused,  # pyright: ignore[reportArgumentType]
        grants=grants,
    )


def test_a_membership_grants_its_role_across_the_tenant_with_its_set_at_and_set_by() -> None:
    memberships, grants = _Memberships(), FakeGrantStore()

    record_membership(_writes(memberships, grants), MembershipFact(_T, "usr_b", Role.CONTRIBUTOR, _AT, "usr_a"))

    assert memberships.facts == [MembershipFact(_T, "usr_b", Role.CONTRIBUTOR, _AT, "usr_a")]
    assert grants(_T).facts == [GrantFact("usr_b", None, builtin_role_id(_T, Role.CONTRIBUTOR), _AT, "usr_a")]


def test_a_removal_revokes_every_grant_whatever_its_area() -> None:
    memberships, grants = _Memberships(), FakeGrantStore()
    writes = _writes(memberships, grants)
    record_membership(writes, MembershipFact(_T, "usr_b", Role.GUEST, _AT, "usr_a"))
    grants(_T).record(GrantFact("usr_b", "proj_x", builtin_role_id(_T, Role.CONTRIBUTOR), _AT, "usr_a"))

    record_membership(writes, MembershipFact(_T, "usr_b", None, _AT, "usr_a"))

    assert grants(_T).grants_of("usr_b") == []
    assert grants(_T).facts[-2:] == [
        GrantFact("usr_b", None, None, _AT, "usr_a"),
        GrantFact("usr_b", "proj_x", None, _AT, "usr_a"),
    ]

    record_membership(writes, MembershipFact(_T, "usr_b", Role.GUEST, _AT, "usr_a"))

    assert [(g.area, g.role.role_id) for g in grants(_T).grants_of("usr_b")] == [
        (TENANT, builtin_role_id(_T, Role.GUEST))
    ]
