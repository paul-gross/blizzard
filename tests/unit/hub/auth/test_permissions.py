"""``src/winter_fleet/hub/auth/permissions.py`` — permissions, their role bundles, and the hub-level grants (unit tier)."""

from __future__ import annotations

import pytest

from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.auth.memberships import MEMBERSHIP_ROLES
from winter_fleet.hub.auth.permissions import (
    HUB_PERMISSIONS,
    PROJECT_VERBS,
    ROLE_PERMISSIONS,
    TENANT_ONLY,
    VERB_HELP,
    expand,
    may_edit_chunks,
    permissions_for,
)


def test_pending_holds_no_permissions() -> None:
    assert expand(Role.PENDING) == frozenset()


def test_guest_holds_fleet_view_and_nothing_else() -> None:
    all_permissions = {
        Permission.FLEET_VIEW,
        Permission.CHUNK_INGEST,
        Permission.CHUNK_CONTROL,
        Permission.QUESTION_ANSWER,
        Permission.GATE_RESOLVE,
        Permission.QUEUE_REORDER,
        Permission.RUNNER_PAUSE,
        Permission.RUNNER_RETIRE,
        Permission.RUNNER_ADD,
        Permission.GRAPH_EDIT,
        Permission.USER_MANAGE,
        Permission.TRANSCRIPT_READ,
        Permission.ANALYTICS_ADMIN,
        Permission.CONFIG_EDIT,
    }
    guest = expand(Role.GUEST)
    assert Permission.FLEET_VIEW in guest
    assert guest == {Permission.FLEET_VIEW}
    assert guest & (all_permissions - {Permission.FLEET_VIEW}) == frozenset()


def test_fleet_view_belongs_to_guest_and_above() -> None:
    for role in (Role.GUEST, Role.CONTRIBUTOR, Role.ADMIN, Role.SUPERUSER):
        assert Permission.FLEET_VIEW in expand(role)
    assert Permission.FLEET_VIEW not in expand(Role.PENDING)


def test_every_role_is_declared_in_the_map() -> None:
    assert set(ROLE_PERMISSIONS) == set(Role)


def test_roles_are_cumulative_superuser_admin_contributor_guest_pending() -> None:
    """The role order (superuser > admin > contributor > guest > pending) holds as a
    permission-bundle superset chain; ``superuser`` equals ``admin`` in #91 since its
    only extra authority is a per-action rule in #94, not a distinct permission bit."""
    pending = expand(Role.PENDING)
    guest = expand(Role.GUEST)
    contributor = expand(Role.CONTRIBUTOR)
    admin = expand(Role.ADMIN)
    superuser = expand(Role.SUPERUSER)
    assert pending <= guest <= contributor <= admin <= superuser
    assert pending < guest < contributor < admin
    assert admin == superuser


def test_user_manage_is_admin_and_above() -> None:
    """``user:manage`` is held by ``admin``+, since the admin page is gated on it; the
    "only ``superuser`` grants ``admin``" rule lives in user management (#94), not
    this permission's tier."""
    for role in (Role.ADMIN, Role.SUPERUSER):
        assert Permission.USER_MANAGE in expand(role)
    for role in (Role.PENDING, Role.GUEST, Role.CONTRIBUTOR):
        assert Permission.USER_MANAGE not in expand(role)


def test_runner_pause_and_graph_edit_are_admin_and_above() -> None:
    for role in (Role.ADMIN, Role.SUPERUSER):
        assert Permission.RUNNER_PAUSE in expand(role)
        assert Permission.GRAPH_EDIT in expand(role)
    for role in (Role.PENDING, Role.GUEST, Role.CONTRIBUTOR):
        assert Permission.RUNNER_PAUSE not in expand(role)
        assert Permission.GRAPH_EDIT not in expand(role)


def test_runner_add_is_admin_and_above() -> None:
    """``runner:add`` mints a runner credential, so a contributor never holds it."""
    for role in (Role.ADMIN, Role.SUPERUSER):
        assert Permission.RUNNER_ADD in expand(role)
    for role in (Role.PENDING, Role.GUEST, Role.CONTRIBUTOR):
        assert Permission.RUNNER_ADD not in expand(role)


def test_runner_retire_is_admin_and_above() -> None:
    for role in (Role.ADMIN, Role.SUPERUSER):
        assert Permission.RUNNER_RETIRE in expand(role)
    for role in (Role.PENDING, Role.GUEST, Role.CONTRIBUTOR):
        assert Permission.RUNNER_RETIRE not in expand(role)


def test_analytics_admin_is_admin_and_above() -> None:
    """``analytics:admin`` gates the forced re-derive route — a
    mutation, so above the read-only ``transcript:read``, not ``contributor``+."""
    for role in (Role.ADMIN, Role.SUPERUSER):
        assert Permission.ANALYTICS_ADMIN in expand(role)
    for role in (Role.PENDING, Role.GUEST, Role.CONTRIBUTOR):
        assert Permission.ANALYTICS_ADMIN not in expand(role)


def test_transcript_read_is_contributor_and_above() -> None:
    """``transcript:read`` is held by ``contributor``+ — not by
    ``guest``, which holds every other read: a transcript carries everything a worker
    saw, not just the fleet's state."""
    for role in (Role.CONTRIBUTOR, Role.ADMIN, Role.SUPERUSER):
        assert Permission.TRANSCRIPT_READ in expand(role)
    for role in (Role.PENDING, Role.GUEST):
        assert Permission.TRANSCRIPT_READ not in expand(role)


def test_operating_write_permissions_are_contributor_and_above() -> None:
    operating = {
        Permission.CHUNK_INGEST,
        Permission.CHUNK_CONTROL,
        Permission.QUESTION_ANSWER,
        Permission.GATE_RESOLVE,
        Permission.QUEUE_REORDER,
    }
    for role in (Role.CONTRIBUTOR, Role.ADMIN, Role.SUPERUSER):
        assert operating <= expand(role)
    assert operating.isdisjoint(expand(Role.PENDING))
    assert operating.isdisjoint(expand(Role.GUEST))


def test_expand_returns_a_frozenset() -> None:
    assert isinstance(expand(Role.ADMIN), frozenset)


def test_config_edit_is_admin_and_above() -> None:
    for role in (Role.ADMIN, Role.SUPERUSER):
        assert Permission.CONFIG_EDIT in expand(role)
    for role in (Role.PENDING, Role.GUEST, Role.CONTRIBUTOR):
        assert Permission.CONFIG_EDIT not in expand(role)


def test_hub_permissions_are_the_hub_level_grants() -> None:
    assert {
        Permission.TENANT_ADMIN,
        Permission.MEMBERSHIP_GRANT_ANY,
        Permission.HUB_ADMIN_GRANT,
        Permission.EXPORT_ADMIN,
        Permission.SETTINGS_ADMIN,
    } == HUB_PERMISSIONS


@pytest.mark.parametrize("role", list(Role))
def test_no_role_bundle_expands_to_a_hub_permission(role: Role) -> None:
    assert expand(role).isdisjoint(HUB_PERMISSIONS)


def test_a_membership_carries_guest_contributor_or_admin_only() -> None:
    assert MEMBERSHIP_ROLES == (Role.GUEST, Role.CONTRIBUTOR, Role.ADMIN)
    assert Role.PENDING not in MEMBERSHIP_ROLES
    assert Role.SUPERUSER not in MEMBERSHIP_ROLES


@pytest.mark.parametrize("role", [*MEMBERSHIP_ROLES, None])
def test_permissions_for_a_non_hub_admin_is_the_role_bundle_alone(role: Role | None) -> None:
    expected = frozenset[Permission]() if role is None else expand(role)
    assert permissions_for(role, hub_admin=False) == expected


@pytest.mark.parametrize("role", [*MEMBERSHIP_ROLES, None])
def test_permissions_for_a_hub_admin_adds_the_hub_permissions(role: Role | None) -> None:
    bundle = frozenset[Permission]() if role is None else expand(role)
    assert permissions_for(role, hub_admin=True) == bundle | HUB_PERMISSIONS


def test_a_hub_admin_without_a_membership_holds_no_tenant_permission() -> None:
    assert permissions_for(None, hub_admin=True) == HUB_PERMISSIONS


@pytest.mark.parametrize(("role", "may"), [(Role.GUEST, False), (Role.CONTRIBUTOR, True), (Role.ADMIN, True)])
def test_a_write_may_move_open_chunks_only_for_a_principal_holding_chunk_control(role: Role, may: bool) -> None:
    assert may_edit_chunks(expand(role)) is may


# --- The tenant verb vocabulary --------------------------------------------------

#: ``product:roles``' table: each tenant verb, where it can be held, and the built-in roles that start with it.
_ROLES_TABLE: dict[Permission, tuple[str, frozenset[Role]]] = {
    Permission.FLEET_VIEW: ("project", frozenset({Role.GUEST, Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.TRANSCRIPT_READ: ("project", frozenset({Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.CHUNK_INGEST: ("project", frozenset({Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.CHUNK_CONTROL: ("project", frozenset({Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.QUESTION_ANSWER: ("project", frozenset({Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.GATE_RESOLVE: ("project", frozenset({Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.QUEUE_REORDER: ("project", frozenset({Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.GARDEN_TRIAGE: ("project", frozenset({Role.CONTRIBUTOR, Role.ADMIN})),
    Permission.ROUTINE_EDIT: ("project", frozenset({Role.ADMIN})),
    Permission.CADENCE_EDIT: ("project", frozenset({Role.ADMIN})),
    Permission.LINK_EDIT: ("project", frozenset({Role.ADMIN})),
    Permission.PROJECT_EDIT: ("project", frozenset({Role.ADMIN})),
    Permission.USER_MANAGE: ("project", frozenset({Role.ADMIN})),
    Permission.GRAPH_EDIT: ("tenant", frozenset({Role.ADMIN})),
    Permission.CONFIG_EDIT: ("tenant", frozenset({Role.ADMIN})),
    Permission.RUNNER_ADD: ("tenant", frozenset({Role.ADMIN})),
    Permission.RUNNER_PAUSE: ("tenant", frozenset({Role.ADMIN})),
    Permission.RUNNER_RETIRE: ("tenant", frozenset({Role.ADMIN})),
    Permission.ANALYTICS_ADMIN: ("tenant", frozenset({Role.ADMIN})),
}


def test_the_tenant_verbs_are_every_permission_but_the_hub_level_ones() -> None:
    assert set(_ROLES_TABLE) == set(Permission) - HUB_PERMISSIONS
    assert len(_ROLES_TABLE) == 19


def test_every_tenant_verb_is_held_in_exactly_one_place() -> None:
    assert TENANT_ONLY.isdisjoint(PROJECT_VERBS)
    assert set(_ROLES_TABLE) == TENANT_ONLY | PROJECT_VERBS
    assert {verb for verb, (held_in, _) in _ROLES_TABLE.items() if held_in == "tenant"} == TENANT_ONLY
    assert (len(TENANT_ONLY), len(PROJECT_VERBS)) == (6, 13)


def test_every_tenant_verb_has_help_and_no_hub_level_one_does() -> None:
    assert set(VERB_HELP) == set(_ROLES_TABLE)
    assert all(text.strip() for text in VERB_HELP.values())


@pytest.mark.parametrize("role", [Role.GUEST, Role.CONTRIBUTOR, Role.ADMIN])
def test_each_built_in_role_starts_with_its_column_of_the_roles_table(role: Role) -> None:
    assert expand(role) == {verb for verb, (_, roles) in _ROLES_TABLE.items() if role in roles}
