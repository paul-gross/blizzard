"""The rules of granting (``src/winter_fleet/hub/auth/grants.py``): each refusal on a case of its own, and, where a
change breaks several rules, the one the stated order puts first."""

from __future__ import annotations

from dataclasses import replace

import pytest

from winter_fleet.auth_core import Permission
from winter_fleet.auth_core import Role as BuiltinRole
from winter_fleet.hub.auth.grants import (
    BeyondActor,
    BuiltinAdmin,
    GrantChoices,
    GrantRefusal,
    LastAdmin,
    NotAMember,
    OutranksActor,
    OwnGrant,
    TenantStanding,
    VerbLacked,
    VerbNeeded,
    grant_refusal,
    identity_refusal,
    invitation_refusal,
    may_act_as,
    removal_refusal,
    role_edit_refusal,
)
from winter_fleet.hub.auth.permissions import HUB_PERMISSIONS, PROJECT_VERBS, ROLE_PERMISSIONS
from winter_fleet.hub.auth.reach import (
    EMPTY_REACH,
    EVERY_VERB,
    TENANT,
    TENANT_VERBS,
    Area,
    AutomationIdentity,
    Grant,
    Principal,
    Project,
    Role,
    Session,
    reach_of,
)
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.tenancy import TenantId

_T = TenantId("ten_a")
_P, _Q = Project(ProjectId("proj_p")), Project(ProjectId("proj_q"))
_GUEST = Role("rol_guest", "guest", "guest", ROLE_PERMISSIONS[BuiltinRole.GUEST], 1)
_CONTRIBUTOR = Role("rol_contributor", "contributor", "contributor", ROLE_PERMISSIONS[BuiltinRole.CONTRIBUTOR], 1)
_ADMIN = Role("rol_admin", "admin", "admin", TENANT_VERBS, 1)
_MANAGER = Role("rol_manager", "manager", None, frozenset({Permission.USER_MANAGE, Permission.FLEET_VIEW}), 1)
_ROLES = {BuiltinRole.GUEST: _GUEST, BuiltinRole.CONTRIBUTOR: _CONTRIBUTOR, BuiltinRole.ADMIN: _ADMIN}

#: Everyone of the tenant and what they hold; ``left`` holds a grant and no membership.
_HELD: dict[str, dict[Area, Role]] = {
    "admin": {TENANT: _ADMIN},
    "manager": {TENANT: _MANAGER},
    "guest": {TENANT: _GUEST},
    "contributor": {TENANT: _CONTRIBUTOR},
    "p-admin": {_P: _ADMIN},
    "p-worker": {TENANT: _GUEST, _P: _CONTRIBUTOR},
    "every-project": {_P: _ADMIN, _Q: _ADMIN},
    "left": {TENANT: _ADMIN},
}


def _standing(*more_admins: str) -> TenantStanding:
    held = {**_HELD, **{name: {TENANT: _ADMIN} for name in more_admins}}
    return TenantStanding.read(
        _T,
        members=[name for name in held if name != "left"],
        held={name: [Grant(name, area, role) for area, role in grants.items()] for name, grants in held.items()},
        roles=_ROLES,
    )


def _actor(name: str) -> Principal:
    grants = [Grant(name, area, role) for area, role in _HELD.get(name, {TENANT: _ADMIN}).items()]
    return Principal(name, Session(), None, reach_of(grants), frozenset())


_HUB_ADMIN = Principal("hub-admin", Session(), None, EMPTY_REACH, HUB_PERMISSIONS)


def _kind(refusal: GrantRefusal | None) -> type[Exception] | None:
    return None if refusal is None else type(refusal)


@pytest.mark.parametrize(
    ("actor", "subject", "area", "to", "refused"),
    [
        pytest.param("admin", "guest", TENANT, _ADMIN, None, id="admin-grants-admin"),
        pytest.param("second", "admin", TENANT, _GUEST, None, id="admin-demotes-another"),
        pytest.param("manager", "guest", TENANT, None, None, id="takes-a-role-within-reach"),
        pytest.param("p-admin", "guest", _P, _CONTRIBUTOR, None, id="project-admin-grants-in-their-project"),
        # `admin` in a project counts its project verbs alone, which the project's admin holds.
        pytest.param("p-admin", "guest", _P, _ADMIN, None, id="project-admin-grants-admin-there"),
        pytest.param("guest", "guest", TENANT, _ADMIN, OwnGrant, id="own-before-verb-needed"),
        pytest.param("guest", "nobody", TENANT, _ADMIN, VerbNeeded, id="verb-needed-before-no-member"),
        pytest.param("p-admin", "guest", TENANT, _GUEST, VerbNeeded, id="project-admin-across-the-tenant"),
        pytest.param("p-admin", "guest", _Q, _GUEST, VerbNeeded, id="project-admin-in-another-project"),
        pytest.param("manager", "nobody", TENANT, _ADMIN, NotAMember, id="no-member-before-beyond"),
        pytest.param("manager", "left", TENANT, _GUEST, NotAMember, id="a-grant-without-a-membership-counts-nowhere"),
        pytest.param("manager", "admin", TENANT, _ADMIN, OutranksActor, id="outranks-before-beyond-and-last-admin"),
        pytest.param("p-admin", "admin", _P, _GUEST, OutranksActor, id="tenant-admin-outranks-in-a-project"),
        pytest.param("manager", "guest", TENANT, _CONTRIBUTOR, BeyondActor, id="role-beyond-the-actor"),
    ],
)
def test_a_grant_is_refused_by_the_first_rule_that_applies(
    actor: str, subject: str, area: Area, to: Role | None, refused: type[Exception] | None
) -> None:
    standing = _standing("second")

    assert _kind(grant_refusal(_actor(actor), standing.person(subject), area, to)) is refused


@pytest.mark.parametrize(
    ("actor", "subject", "refused"),
    [
        pytest.param("second", "admin", None, id="admin-removes-another"),
        pytest.param("manager", "guest", None, id="within-reach"),
        pytest.param("guest", "guest", OwnGrant, id="own-before-verb-needed"),
        pytest.param("every-project", "nobody", VerbNeeded, id="admin-of-every-project"),
        pytest.param("manager", "nobody", NotAMember, id="no-member"),
        pytest.param("manager", "admin", OutranksActor, id="holds-a-verb-the-actor-lacks"),
        pytest.param("manager", "p-worker", OutranksActor, id="holds-one-in-a-project-alone"),
    ],
)
def test_a_removal_is_refused_by_the_first_rule_that_applies(
    actor: str, subject: str, refused: type[Exception] | None
) -> None:
    assert _kind(removal_refusal(_actor(actor), _standing("second").person(subject))) is refused


def test_the_last_admin_is_neither_demoted_nor_removed_but_may_be_granted_admin_again() -> None:
    # An admin who is no longer a member is no other admin, and neither is a project's.
    last, actor = _standing().person("admin"), _actor("outside-admin")

    assert _kind(grant_refusal(actor, last, TENANT, _GUEST)) is LastAdmin
    assert _kind(grant_refusal(actor, last, TENANT, None)) is LastAdmin
    assert _kind(removal_refusal(actor, last)) is LastAdmin
    assert grant_refusal(actor, last, TENANT, _ADMIN) is None
    assert grant_refusal(actor, last, _P, _GUEST) is None


def test_a_holder_of_grant_any_answers_to_own_grant_and_last_admin_alone() -> None:
    standing = _standing()

    assert grant_refusal(_HUB_ADMIN, standing.person("nobody"), TENANT, _ADMIN) is None
    assert removal_refusal(_HUB_ADMIN, standing.person("contributor")) is None
    assert invitation_refusal(_HUB_ADMIN, _ADMIN, TENANT) is None
    assert _kind(grant_refusal(_HUB_ADMIN, standing.person("hub-admin"), TENANT, _ADMIN)) is OwnGrant
    assert _kind(removal_refusal(_HUB_ADMIN, standing.person("admin"))) is LastAdmin
    # The exception covers a tenant-wide grant alone.
    assert _kind(grant_refusal(_HUB_ADMIN, standing.person("guest"), _P, _GUEST)) is VerbNeeded


@pytest.mark.parametrize(
    ("actor", "role", "area", "refused"),
    [
        ("admin", _ADMIN, TENANT, None),
        ("manager", _GUEST, TENANT, None),
        ("p-admin", _ADMIN, _P, None),
        ("every-project", _GUEST, TENANT, VerbNeeded),
        ("manager", _CONTRIBUTOR, TENANT, BeyondActor),
    ],
)
def test_nobody_invites_beyond_their_own_reach(
    actor: str, role: Role, area: Area, refused: type[Exception] | None
) -> None:
    assert _kind(invitation_refusal(_actor(actor), role, area)) is refused


def test_a_role_is_edited_only_by_verbs_the_actor_holds_across_the_tenant() -> None:
    manager, view = _actor("manager"), frozenset({Permission.FLEET_VIEW})

    assert role_edit_refusal(manager, _GUEST, frozenset()) is None
    # A verb the edit leaves alone is not asked of the actor.
    assert role_edit_refusal(manager, _CONTRIBUTOR, _CONTRIBUTOR.verbs | {Permission.USER_MANAGE}) is None
    assert _kind(role_edit_refusal(manager, _GUEST, view | {Permission.GRAPH_EDIT})) is BeyondActor
    assert _kind(role_edit_refusal(manager, _CONTRIBUTOR, view)) is BeyondActor
    assert _kind(role_edit_refusal(_actor("admin"), _ADMIN, view)) is BuiltinAdmin
    assert _kind(role_edit_refusal(_actor("p-admin"), _ADMIN, view)) is VerbNeeded


def _identity(role: Role, area: Area) -> AutomationIdentity:
    return AutomationIdentity("aid_1", "gardener", Grant("aid_1", area, role))


def test_an_identity_takes_the_verbs_of_the_grant_it_has_and_of_the_one_it_would_get() -> None:
    p_admin, contributor_here = _actor("p-admin"), _identity(_CONTRIBUTOR, _P)

    assert identity_refusal(p_admin, None, (_ADMIN, _P)) is None
    assert identity_refusal(p_admin, contributor_here, (_GUEST, _P)) is None
    assert identity_refusal(p_admin, contributor_here, None) is None
    assert _kind(identity_refusal(p_admin, contributor_here, (_GUEST, _Q))) is VerbNeeded
    assert _kind(identity_refusal(p_admin, _identity(_GUEST, TENANT), None)) is VerbNeeded
    assert _kind(identity_refusal(_actor("manager"), _identity(_ADMIN, TENANT), (_GUEST, TENANT))) is BeyondActor
    assert _kind(identity_refusal(_actor("manager"), None, (_CONTRIBUTOR, _P))) is BeyondActor


def test_nothing_changes_the_identity_it_acts_as() -> None:
    itself = _identity(_ADMIN, TENANT)
    acting = replace(_actor("admin"), identity=itself)

    assert _kind(identity_refusal(acting, itself, None)) is OwnGrant
    assert _kind(grant_refusal(acting, itself, TENANT, _GUEST)) is OwnGrant
    assert grant_refusal(_actor("admin"), itself, TENANT, _GUEST) is None


def test_only_someone_holding_an_identitys_verbs_in_its_area_has_something_act_as_it() -> None:
    assert may_act_as(_actor("p-admin"), _identity(_CONTRIBUTOR, _P))
    assert may_act_as(_actor("contributor"), _identity(_CONTRIBUTOR, _Q))
    assert not may_act_as(_actor("p-admin"), _identity(_CONTRIBUTOR, _Q))
    assert not may_act_as(_actor("contributor"), _identity(_ADMIN, _P))


def test_a_refusal_names_the_first_verb_lacked_and_where() -> None:
    refusal = removal_refusal(_actor("manager"), _standing().person("p-worker"))

    assert isinstance(refusal, VerbLacked)
    lacked = _CONTRIBUTOR.verbs & PROJECT_VERBS - _MANAGER.verbs
    assert (refusal.verb, refusal.area) == (min(lacked), _P)


def test_an_actor_reaches_no_more_than_the_read_gives_and_never_more_than_they_came_with() -> None:
    standing = _standing()

    demoted = Principal("guest", Session(), None, EVERY_VERB, frozenset())
    assert standing.acting(demoted).reach.tenant == _GUEST.verbs
    limited = Principal("admin", Session(), None, reach_of([Grant("admin", TENANT, _GUEST)]), frozenset())
    assert standing.acting(limited).reach.tenant == _GUEST.verbs
    removed = Principal("left", Session(), None, EVERY_VERB, frozenset())
    assert standing.acting(removed).reach == EMPTY_REACH
    assert standing.acting(_HUB_ADMIN) == _HUB_ADMIN


def test_the_choices_offered_are_the_changes_the_rules_admit() -> None:
    choices = GrantChoices(_actor("manager"), _standing())

    assert (choices.assignable("guest"), choices.revocable("guest")) == ([BuiltinRole.GUEST], True)
    assert (choices.assignable("admin"), choices.revocable("admin")) == ([], False)
    assert (choices.assignable("manager"), choices.revocable("manager")) == ([], False)
    last = GrantChoices(_HUB_ADMIN, _standing())
    assert (last.assignable("admin"), last.revocable("admin")) == ([BuiltinRole.ADMIN], False)
