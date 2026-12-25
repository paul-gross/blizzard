"""``FederationClient`` — what a hub-IdP sign-in needs of the runner or host it names — and who may be signed in to
one (unit tier).

Pins each refusal and their order; the route's mapping to the one identical 400 and the retired 403 is pinned in
``tests/component/hub/api/test_idp_authorize.py``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.auth.reach import TENANT, TENANT_VERBS, Grant, Project
from winter_fleet.hub.auth.reach import Role as TenantRole
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.runners.federation import (
    FederationClient,
    SignedInReach,
    SignInEnded,
    UnknownFederationClient,
    confirm_sign_in,
    signed_in_reach,
)
from winter_fleet.hub.domain.runners.host import Host, HostRetired
from winter_fleet.hub.domain.runners.registration import RunnerRegistration, RunnerRetired
from winter_fleet.hub.tenancy import TenantId

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_TENANT = TenantId("ten_one")
_REDIRECT = "http://box/callback"
_OTHER = "http://elsewhere/callback"

_RUNNER = RunnerRegistration(runner_id="rn_a", name="a", added_at=_T0, hub_paused=False, redirect_uris=(_REDIRECT,))
_HOST = Host(host_id="hs_a", name="box", added_at=_T0, token_hash="hash", redirect_uris=(_REDIRECT,))
_RETIRED_RUNNER = replace(_RUNNER, retired=True, retired_at=_T0, retired_by="op")
_RETIRED_HOST = replace(_HOST, token_hash=None, retired=True, retired_at=_T0, retired_by="op")

_RECORDS = [_RUNNER, _HOST]

_GUEST = TenantRole("rol_g", "guest", "guest", frozenset({Permission.FLEET_VIEW}), 1)
_ADMIN = TenantRole("rol_a", "admin", "admin", TENANT_VERBS, 1)
_CONTRIBUTOR = TenantRole("rol_c", "renamed", "contributor", TENANT_VERBS - {Permission.USER_MANAGE}, 1)
_OPERATOR = TenantRole("rol_o", "operator", None, frozenset({Permission.FLEET_VIEW, Permission.CHUNK_CONTROL}), 1)
_BLIND = TenantRole("rol_b", "blind", None, frozenset({Permission.CHUNK_CONTROL}), 1)
_MEMBER = [Grant("usr_a", TENANT, _CONTRIBUTOR)]
_WINTER = ProjectId("prj_winter")
_PROJECT_ONLY = [Grant("usr_a", Project(_WINTER), _ADMIN)]
_RETIRED = [(_RETIRED_RUNNER, RunnerRetired), (_RETIRED_HOST, HostRetired)]


@pytest.mark.parametrize("record", _RECORDS)
def test_a_member_at_a_registered_redirect_is_federated_with_their_role(record: RunnerRegistration | Host) -> None:
    client = FederationClient(_TENANT, record)
    client.admit(_REDIRECT)
    assert client.federate(_REDIRECT, grants=_MEMBER).role is Role.CONTRIBUTOR


@pytest.mark.parametrize("record", _RECORDS)
def test_an_unregistered_redirect_is_an_unknown_client_before_and_after_authentication(
    record: RunnerRegistration | Host,
) -> None:
    client = FederationClient(_TENANT, record)
    with pytest.raises(UnknownFederationClient):
        client.admit(_OTHER)
    with pytest.raises(UnknownFederationClient):
        client.federate(_OTHER, grants=_MEMBER)


@pytest.mark.parametrize("record", _RECORDS)
@pytest.mark.parametrize("grants", [None, [], _PROJECT_ONLY, [Grant("usr_a", TENANT, _BLIND)]])
def test_no_view_across_the_tenant_is_an_unknown_client(
    record: RunnerRegistration | Host, grants: list[Grant] | None
) -> None:
    with pytest.raises(UnknownFederationClient):
        FederationClient(_TENANT, record).federate(_REDIRECT, grants=grants)


@pytest.mark.parametrize(("record", "retired"), _RETIRED)
def test_a_retired_client_is_told_apart_only_by_a_member_at_a_registered_redirect(
    record: RunnerRegistration | Host, retired: type[Exception]
) -> None:
    client = FederationClient(_TENANT, record)
    with pytest.raises(retired):
        client.federate(_REDIRECT, grants=_MEMBER)
    with pytest.raises(UnknownFederationClient):
        client.federate(_OTHER, grants=_MEMBER)
    with pytest.raises(UnknownFederationClient):
        client.federate(_REDIRECT, grants=_PROJECT_ONLY)


def test_the_verbs_held_across_the_tenant_are_sorted_and_a_project_adds_none() -> None:
    grants = [Grant("usr_a", TENANT, _GUEST), Grant("usr_a", Project(_WINTER), _ADMIN)]
    assert signed_in_reach(grants) == SignedInReach(Role.GUEST, (Permission.FLEET_VIEW,))
    held = signed_in_reach([Grant("usr_a", TENANT, _ADMIN)])
    assert held is not None
    assert [verb.value for verb in held.verbs] == sorted(verb.value for verb in TENANT_VERBS)


def test_a_built_in_role_is_named_by_how_it_was_seeded_and_a_defined_one_as_guest() -> None:
    assert signed_in_reach(_MEMBER) == SignedInReach(
        Role.CONTRIBUTOR, tuple(sorted(_CONTRIBUTOR.verbs, key=lambda verb: verb.value))
    )
    assert signed_in_reach([Grant("usr_a", TENANT, _OPERATOR)]) == SignedInReach(
        Role.GUEST, (Permission.CHUNK_CONTROL, Permission.FLEET_VIEW)
    )


@pytest.mark.parametrize("grants", [None, [], _PROJECT_ONLY, [Grant("usr_a", TENANT, _BLIND)]])
def test_a_sign_in_ends_without_view_across_the_tenant(grants: list[Grant] | None) -> None:
    with pytest.raises(SignInEnded):
        confirm_sign_in(grants)
    assert confirm_sign_in(_MEMBER) == signed_in_reach(_MEMBER)
