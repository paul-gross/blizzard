"""``src/winter_fleet/hub/auth/reach.py`` — what grants add up to in each area, and the overlap of two reaches (unit
tier)."""

from __future__ import annotations

from winter_fleet.auth_core import Permission
from winter_fleet.auth_core import Role as BuiltinRole
from winter_fleet.hub.auth.permissions import ROLE_PERMISSIONS
from winter_fleet.hub.auth.reach import (
    ALL_PROJECTS,
    EMPTY_REACH,
    EVERY_VERB,
    TENANT,
    TENANT_VERBS,
    Grant,
    Project,
    Reach,
    Role,
    reach_of,
    tenant_role,
)
from winter_fleet.hub.domain.projects.model import ProjectId

_P = ProjectId("proj_p")
_Q = ProjectId("proj_q")
_GUEST = Role("rol_guest", "guest", "guest", ROLE_PERMISSIONS[BuiltinRole.GUEST], 1)
_CONTRIBUTOR = Role("rol_contributor", "contributor", "contributor", ROLE_PERMISSIONS[BuiltinRole.CONTRIBUTOR], 1)
_ADMIN = Role("rol_admin", "admin", "admin", TENANT_VERBS, 1)
_RUNNERS = Role("rol_runners", "runners", None, frozenset({Permission.RUNNER_PAUSE, Permission.CHUNK_CONTROL}), 1)


def test_a_project_role_adds_to_the_tenant_wide_one_inside_its_project_only() -> None:
    reach = reach_of([Grant("usr_a", TENANT, _GUEST), Grant("usr_a", Project(_P), _CONTRIBUTOR)])

    assert reach.verbs_in(Project(_P)) == ROLE_PERMISSIONS[BuiltinRole.CONTRIBUTOR]
    assert reach.verbs_in(Project(_Q)) == ROLE_PERMISSIONS[BuiltinRole.GUEST]
    assert reach.verbs_in(TENANT) == ROLE_PERMISSIONS[BuiltinRole.GUEST]
    assert reach.allows(Permission.CHUNK_CONTROL, Project(_P))
    assert not reach.allows(Permission.CHUNK_CONTROL, Project(_Q))
    assert not reach.allows(Permission.CHUNK_CONTROL, TENANT)


def test_a_tenant_only_verb_in_a_project_grant_counts_nowhere() -> None:
    reach = reach_of([Grant("usr_a", Project(_P), _RUNNERS)])

    assert not reach.allows(Permission.RUNNER_PAUSE, Project(_P))
    assert not reach.allows(Permission.RUNNER_PAUSE, TENANT)
    assert reach.where(Permission.RUNNER_PAUSE) == frozenset()
    assert reach.projects == {_P: frozenset({Permission.CHUNK_CONTROL})}


def test_a_tenant_only_verb_held_tenant_wide_counts_at_the_tenant_alone() -> None:
    reach = reach_of([Grant("usr_a", TENANT, _ADMIN)])

    assert reach.allows(Permission.GRAPH_EDIT, TENANT)
    assert not reach.allows(Permission.GRAPH_EDIT, Project(_P))
    assert reach.allows(Permission.CHUNK_CONTROL, Project(_P))


def test_meet_allows_a_verb_only_where_both_sides_do() -> None:
    left = Reach(tenant=frozenset({Permission.FLEET_VIEW}), projects={_P: frozenset({Permission.CHUNK_CONTROL})})
    right = Reach(
        tenant=frozenset({Permission.FLEET_VIEW, Permission.CHUNK_INGEST}),
        projects={_Q: frozenset({Permission.CHUNK_CONTROL})},
    )

    met = left.meet(right)

    assert met.tenant == frozenset({Permission.FLEET_VIEW})
    assert met.verbs_in(Project(_P)) == frozenset({Permission.FLEET_VIEW})
    assert met.verbs_in(Project(_Q)) == frozenset({Permission.FLEET_VIEW})
    assert not met.allows(Permission.CHUNK_CONTROL, Project(_P))
    assert not met.allows(Permission.CHUNK_INGEST, TENANT)


def test_meet_keeps_a_project_verb_one_side_holds_tenant_wide_and_the_other_in_that_project() -> None:
    wide = Reach(tenant=frozenset({Permission.CHUNK_CONTROL}))
    narrow = Reach(projects={_P: frozenset({Permission.CHUNK_CONTROL})})

    met = wide.meet(narrow)

    assert met.allows(Permission.CHUNK_CONTROL, Project(_P))
    assert not met.allows(Permission.CHUNK_CONTROL, Project(_Q))
    assert met == narrow


def test_where_names_every_project_for_a_verb_held_tenant_wide_and_else_the_projects_granting_it() -> None:
    reach = reach_of([Grant("usr_a", TENANT, _GUEST), Grant("usr_a", Project(_P), _CONTRIBUTOR)])

    assert reach.where(Permission.FLEET_VIEW) is ALL_PROJECTS
    assert reach.where(Permission.CHUNK_CONTROL) == frozenset({_P})


def test_covers_a_project_any_verb_counts_in() -> None:
    reach = reach_of([Grant("usr_a", Project(_P), _GUEST)])

    assert reach.covers(_P)
    assert not reach.covers(_Q)
    assert EVERY_VERB.covers(_Q)


def test_includes_holds_when_every_verb_of_the_other_is_held_in_its_area() -> None:
    guest_in_p = reach_of([Grant("usr_a", Project(_P), _GUEST)])
    contributor_in_p = reach_of([Grant("usr_a", Project(_P), _CONTRIBUTOR)])

    assert contributor_in_p.includes(guest_in_p)
    assert not guest_in_p.includes(contributor_in_p)
    assert EVERY_VERB.includes(contributor_in_p)
    assert not contributor_in_p.includes(EVERY_VERB)
    assert guest_in_p.includes(EMPTY_REACH)


def test_a_member_is_shown_the_tenant_wide_grants_built_in_role_else_pending() -> None:
    assert tenant_role([Grant("usr_a", TENANT, _ADMIN), Grant("usr_a", Project(_P), _GUEST)]) is BuiltinRole.ADMIN
    assert tenant_role([Grant("usr_a", Project(_P), _CONTRIBUTOR)]) is BuiltinRole.PENDING
    assert tenant_role([Grant("usr_a", TENANT, _RUNNERS)]) is BuiltinRole.PENDING
    assert tenant_role([]) is BuiltinRole.PENDING
