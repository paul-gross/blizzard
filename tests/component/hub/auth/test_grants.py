"""Roles and grants over a wired hub: a tenant founded afterwards holds the three built-in roles and its first admin's
grant, a new invitation names its role's id, a deleted tenant leaves no role, verb, grant or invitation behind, and a
membership change writes its grant — a removal revoking every grant the person holds, project grants too, so a person
added again holds only what that addition grants."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_project,
    default_tenant,
    hub_scoped,
    scoped_connections,
    seed_user,
)
from winter_fleet.auth_core import Role
from winter_fleet.foundation.tenants import TenantDeletionState
from winter_fleet.hub.auth.grants import BUILTIN_ROLE_VERBS, BuiltinRoleMissing, GrantFact, VerbNeeded
from winter_fleet.hub.auth.internal.grant_repository import GrantRepository
from winter_fleet.hub.auth.invitations import InvitationService
from winter_fleet.hub.auth.memberships import TenantMembers
from winter_fleet.hub.auth.models import ResolvedIdentity, User
from winter_fleet.hub.auth.permissions import HUB_PERMISSIONS, permissions_for
from winter_fleet.hub.auth.reach import EMPTY_REACH, EVERY_VERB, TENANT, Area, Principal, Project, Session
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.tenancy.administration import TenantAdministration
from winter_fleet.hub.domain.tenancy.teardown import TenantTeardown
from winter_fleet.hub.store import schema
from winter_fleet.hub.tenancy import TenantId

#: The tables the roles and grants added, and the invitations that now name a role's id.
_ADDED = (schema.roles, schema.role_verbs, schema.grant_facts, schema.invitations)

#: A hub administrator who is no member of any tenant.
_CREATOR = Principal("usr_creator", Session(), None, EMPTY_REACH, HUB_PERMISSIONS)


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    default_tenant(hub.engine)
    return hub


def _grants(hub: HubHarness, tenant: TenantId) -> GrantRepository:
    return GrantRepository(scoped_connections(hub.engine, tenant))


def _roles(grants: GrantRepository) -> dict[Role, str]:
    return {role: grants.builtin_role_id(role) for role in BUILTIN_ROLE_VERBS}


def _held(grants: GrantRepository, holder_id: str) -> list[tuple[Area, str]]:
    """Each grant ``holder_id`` holds in force, as its area and its role's id."""
    return [(g.area, g.role.role_id) for g in grants.grants_of(holder_id)]


def _rows(hub: HubHarness, table: sa.Table, tenant: TenantId) -> list[sa.Row[Any]]:
    with hub.engine.connect() as conn:
        statement = sa.select(table).where(table.c.tenant_id == tenant).order_by(*table.primary_key.columns)
        return list(conn.execute(hub_scoped(statement)).all())


def _actor(user: User, tenant: TenantId) -> ResolvedIdentity:
    """``user`` as a hub administrator acting in ``tenant`` — who may add a person holding no membership."""
    return ResolvedIdentity(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        tenant=tenant,
        role=Role.ADMIN,
        permissions=permissions_for(Role.ADMIN, True),
        hub_admin=True,
    )


def _created(hub: HubHarness, admin: User | None = None) -> TenantId:
    return (
        hub.resolve_hub(TenantAdministration)
        .create("acme", admin_user_id=None if admin is None else admin.user_id, by="usr_creator")
        .tenant_id
    )


def test_a_tenant_founded_afterwards_holds_the_three_roles_and_its_first_admins_grant(hub: HubHarness) -> None:
    founder = seed_user(hub, username="fay", role=Role.PENDING)

    tenant = _created(hub, founder)

    grants = _grants(hub, tenant)
    roles = _roles(grants)
    assert set(roles) == {Role.GUEST, Role.CONTRIBUTOR, Role.ADMIN}
    assert len(_rows(hub, schema.roles, tenant)) == 3
    verbs = {(r.role_id, r.verb) for r in _rows(hub, schema.role_verbs, tenant)}
    assert verbs == {(roles[role], verb.value) for role, held in BUILTIN_ROLE_VERBS.items() for verb in held}
    assert not any(role_id == roles[Role.ADMIN] for role_id, _ in verbs)
    assert _held(grants, founder.user_id) == [(TENANT, roles[Role.ADMIN])]
    [fact] = _rows(hub, schema.grant_facts, tenant)
    assert (fact.holder_kind, fact.set_by) == ("user", "usr_creator")


def test_a_new_invitation_names_its_roles_id(hub: HubHarness) -> None:
    tenant = _created(hub)
    service = hub.resolve(tenant, InvitationService)

    issued = service.issue(email="ivy@example.com", role=Role.CONTRIBUTOR, lifetime_days=7, actor=_CREATOR)

    [row] = _rows(hub, schema.invitations, tenant)
    assert row.invitation_id == issued.record.invitation.invitation_id
    assert (row.role, row.role_id, row.project_id) == (
        "contributor",
        _grants(hub, tenant).builtin_role_id(Role.CONTRIBUTOR),
        None,
    )


def test_an_invitation_to_a_role_the_tenant_lacks_is_refused_and_writes_nothing(hub: HubHarness) -> None:
    tenant = _created(hub)
    with hub.engine.begin() as conn:
        for table in (schema.role_verbs, schema.roles):
            conn.execute(hub_scoped(sa.delete(table).where(table.c.tenant_id == tenant)))
    service = hub.resolve(tenant, InvitationService)

    with pytest.raises(BuiltinRoleMissing):
        service.issue(email="ivy@example.com", role=Role.GUEST, lifetime_days=7, actor=_CREATOR)

    assert _rows(hub, schema.invitations, tenant) == []


def test_an_admin_demoted_since_their_request_resolved_issues_and_revokes_no_invitation(hub: HubHarness) -> None:
    tenant = default_tenant(hub.engine)
    demoted = Principal(
        seed_user(hub, username="dee", role=Role.GUEST).user_id, Session(), None, EVERY_VERB, frozenset()
    )
    service = hub.resolve(tenant, InvitationService)
    live = service.issue(email="ivy@example.com", role=Role.GUEST, lifetime_days=7, actor=_CREATOR).record

    with pytest.raises(VerbNeeded):
        service.issue(email="eve@example.com", role=Role.GUEST, lifetime_days=7, actor=demoted)
    with pytest.raises(VerbNeeded):
        service.revoke(live.invitation.invitation_id, actor=demoted)

    assert service.list() == [live]


def test_a_deleted_tenant_leaves_none_of_its_roles_verbs_grants_or_invitations(hub: HubHarness) -> None:
    founder = seed_user(hub, username="fay", role=Role.PENDING)
    tenant = _created(hub, founder)
    bystander = _created(hub, founder)
    hub.resolve(tenant, InvitationService).issue(
        email="ivy@example.com", role=Role.GUEST, lifetime_days=7, actor=_actor(founder, tenant).principal()
    )
    assert all(_rows(hub, table, tenant) for table in _ADDED)
    kept = {table.name: _rows(hub, table, bystander) for table in _ADDED}

    progress = hub.resolve_hub(TenantTeardown).delete(tenant, by="usr_closer")

    assert progress.state is TenantDeletionState.DELETED
    assert {table.name: _rows(hub, table, tenant) for table in _ADDED} == {table.name: [] for table in _ADDED}
    assert {table.name: _rows(hub, table, bystander) for table in _ADDED} == kept


def test_a_removed_member_keeps_no_grant_and_regains_only_what_a_new_addition_grants(hub: HubHarness) -> None:
    tenant = default_tenant(hub.engine)
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    person = seed_user(hub, username="pat", role=Role.PENDING)
    members = hub.resolve_hub(TenantMembers)
    actor = _actor(admin, tenant)
    grants = _grants(hub, tenant)
    roles = _roles(grants)
    project = default_project(hub.engine, tenant)

    members.change(actor=actor, subject=members.member(person, tenant=tenant), to_role=Role.CONTRIBUTOR)
    grants.record(GrantFact(person.user_id, project, roles[Role.ADMIN], hub.clock.now(), admin.user_id))
    assert _held(grants, person.user_id) == [
        (TENANT, roles[Role.CONTRIBUTOR]),
        (Project(ProjectId(project)), roles[Role.ADMIN]),
    ]

    members.change(actor=actor, subject=members.member(person, tenant=tenant), to_role=None)

    assert _held(grants, person.user_id) == []

    members.change(actor=actor, subject=members.member(person, tenant=tenant), to_role=Role.GUEST)

    assert _held(grants, person.user_id) == [(TENANT, roles[Role.GUEST])]
    facts = [
        (f.project_id, f.role_id, f.set_by)
        for f in _rows(hub, schema.grant_facts, tenant)
        if f.holder_id == person.user_id
    ]
    assert facts == [
        (None, roles[Role.CONTRIBUTOR], admin.user_id),
        (project, roles[Role.ADMIN], admin.user_id),
        (None, None, admin.user_id),
        (project, None, admin.user_id),
        (None, roles[Role.GUEST], admin.user_id),
    ]


def test_a_role_change_grants_the_new_role_across_the_tenant(hub: HubHarness) -> None:
    tenant = default_tenant(hub.engine)
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    person = seed_user(hub, username="pat", role=Role.PENDING)
    members = hub.resolve_hub(TenantMembers)
    actor = _actor(admin, tenant)
    roles = _roles(_grants(hub, tenant))

    members.change(actor=actor, subject=members.member(person, tenant=tenant), to_role=Role.GUEST)
    members.change(actor=actor, subject=members.member(person, tenant=tenant), to_role=Role.ADMIN)

    assert _held(_grants(hub, tenant), person.user_id) == [(TENANT, roles[Role.ADMIN])]
