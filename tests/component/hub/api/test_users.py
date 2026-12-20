"""``GET /api/users`` / ``POST /api/users/{user_id}/role`` — the deprecated aliases of the members routes, acting
in the request's tenant in their former shape.

Proves the aliases wire the membership rules: gating, 404/400/403/409 mapping, the listing holding the tenant's members
alone, the "takes effect on next request without re-login" AC, and the rendered ``UserView``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import structlog

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    count_queries,
    default_tenant,
    hub_store_connections,
    seed_membership,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Role
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.api.auth_session import TENANT_HEADER
from winter_fleet.hub.auth.errors import RepoErrorFactory
from winter_fleet.hub.auth.facts import AuthFactsService
from winter_fleet.hub.auth.internal.identity_repository import IdentityRepository
from winter_fleet.hub.auth.models import Identity, User


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"bz_session={token}"}


def _seed_users_with_identities(hub: HubHarness, n: int) -> list[User]:
    identities = IdentityRepository(hub_store_connections(hub.engine), RepoErrorFactory(structlog.get_logger("test")))
    users: list[User] = []
    for i in range(n):
        user = seed_user(hub, username=f"user{i}", role=Role.GUEST)
        identities.link(
            Identity(
                provider_name="github",
                subject=str(i),
                user_id=user.user_id,
                handle=f"user{i}",
                created_at=hub.clock.now(),
            )
        )
        users.append(user)
    return users


# --- gating -----------------------------------------------------------------


def test_list_users_is_401_with_no_session(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    assert hub.client.get("/api/users").status_code == 401


def test_list_users_is_403_below_user_manage(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    contributor = seed_user(hub, username="ada", role=Role.CONTRIBUTOR)
    token = seed_session(hub, contributor)

    resp = hub.client.get("/api/users", headers=_cookie(token))
    assert resp.status_code == 403


def test_assign_role_is_403_below_user_manage(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    contributor = seed_user(hub, username="ada", role=Role.CONTRIBUTOR)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, contributor)

    resp = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "contributor"}, headers=_cookie(token))
    assert resp.status_code == 403


# --- listing -----------------------------------------------------------------


def test_list_users_renders_every_row(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN, email="ada@example.com", display_name="Ada")
    seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, admin)

    resp = hub.client.get("/api/users", headers=_cookie(token))
    assert resp.status_code == 200
    body = resp.json()
    assert {u["username"] for u in body} == {"ada", "grace"}
    ada = next(u for u in body if u["username"] == "ada")
    assert ada["display_name"] == "Ada"
    assert ada["email"] == "ada@example.com"
    assert ada["role"] == "admin"
    assert ada["identities"] == []
    assert ada["created_at"]


def test_list_users_carries_the_roles_the_actor_may_assign_each_row(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    seed_user(hub, username="alan", role=Role.ADMIN)
    seed_user(hub, username="grace", role=Role.GUEST)
    root = seed_user(hub, username="root", role=Role.SUPERUSER)

    def assignable(token: str) -> dict[str, list[str]]:
        body = hub.client.get("/api/users", headers=_cookie(token)).json()
        return {u["username"]: u["assignable_roles"] for u in body}

    every = ["pending", "guest", "contributor", "admin"]
    assert assignable(seed_session(hub, admin)) == {"ada": [], "alan": every, "grace": every, "root": every}
    assert assignable(seed_session(hub, root)) == {"ada": every, "alan": every, "grace": every, "root": []}


def test_list_users_query_count_is_independent_of_user_count(tmp_path: Path) -> None:
    """One batched identities read for the whole listing (``list_for_users``), not one
    per row — the statement count must not grow with the account count."""
    (tmp_path / "small").mkdir()
    (tmp_path / "large").mkdir()
    small = build_hub(tmp_path / "small", auth_mode="oauth")
    admin_small = seed_user(small, username="admin", role=Role.ADMIN)
    small_token = seed_session(small, admin_small)
    _seed_users_with_identities(small, 2)
    large = build_hub(tmp_path / "large", auth_mode="oauth")
    admin_large = seed_user(large, username="admin", role=Role.ADMIN)
    large_token = seed_session(large, admin_large)
    _seed_users_with_identities(large, 6)  # 3x the small fixture

    def call(hub: HubHarness, token: str) -> None:
        resp = hub.client.get("/api/users", headers=_cookie(token))
        assert resp.status_code == 200, resp.text

    small_count = count_queries(small.engine, lambda: call(small, small_token))
    large_count = count_queries(large.engine, lambda: call(large, large_token))
    assert small_count == large_count


def test_list_users_identities_are_batched_across_a_lowered_batch_size_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``list_for_users`` batches through :func:`id_batches` (``bzh:bulk-reconstitution``) —
    proves the identity read costs one query per batch, and that each row's identities
    still match ``list_for_user``'s own read, across a lowered ``BATCH_SIZE`` boundary."""
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="admin", role=Role.ADMIN)
    token = seed_session(hub, admin)
    users = [admin, *_seed_users_with_identities(hub, 7)]  # 8 users total: batches of 3, 3, 2

    identities = IdentityRepository(hub_store_connections(hub.engine), RepoErrorFactory(structlog.get_logger("test")))
    user_ids = [u.user_id for u in users]
    assert count_queries(hub.engine, lambda: identities.list_for_users(user_ids)) == 3

    resp = hub.client.get("/api/users", headers=_cookie(token))
    assert resp.status_code == 200, resp.text
    for row in resp.json():
        expected = [(i.provider_name, i.handle) for i in identities.list_for_user(row["user_id"])]
        assert [(i["provider_name"], i["handle"]) for i in row["identities"]] == expected


# --- role assignment -----------------------------------------------------------


def test_admin_promotes_a_guest_to_contributor(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, admin)

    resp = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "contributor"}, headers=_cookie(token))
    assert resp.status_code == 200
    assert resp.json()["role"] == "contributor"


def test_assigned_role_is_returned_by_a_fresh_list_users_read(tmp_path: Path) -> None:
    """Assign-then-read-back: a follow-up ``GET /api/users`` — a
    distinct request from the mutation, mirroring a page reload — must reflect
    the new role, not just the assignment response's own rendered ``UserView``."""
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, admin)

    assign = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "contributor"}, headers=_cookie(token))
    assert assign.status_code == 200

    listing = hub.client.get("/api/users", headers=_cookie(token))
    assert listing.status_code == 200
    grace = next(u for u in listing.json() if u["username"] == "grace")
    assert grace["role"] == "contributor"


def test_role_change_takes_effect_on_the_subjects_next_request_without_re_login(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    admin_token = seed_session(hub, admin)
    guest_token = seed_session(hub, guest)

    assert hub.client.get("/api/chunks", headers=_cookie(guest_token)).status_code == 200

    revoke = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "pending"}, headers=_cookie(admin_token))
    assert revoke.status_code == 200

    # Same session token, no re-login — the resolver reads the membership live: the tenant is one she cannot enter.
    assert hub.client.get("/api/chunks", headers=_cookie(guest_token)).status_code == 404


def test_admin_granting_admin_succeeds(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    contributor = seed_user(hub, username="grace", role=Role.CONTRIBUTOR)
    token = seed_session(hub, admin)

    resp = hub.client.post(f"/api/users/{contributor.user_id}/role", json={"role": "admin"}, headers=_cookie(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "admin"


def test_superuser_granting_admin_succeeds(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    superuser = seed_user(hub, username="root", role=Role.SUPERUSER)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, superuser)

    resp = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "admin"}, headers=_cookie(token))
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"


def test_self_role_change_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    token = seed_session(hub, admin)

    resp = hub.client.post(f"/api/users/{admin.user_id}/role", json={"role": "contributor"}, headers=_cookie(token))
    assert resp.status_code == 403


def test_superuser_is_not_assignable_through_the_api(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    superuser = seed_user(hub, username="root", role=Role.SUPERUSER)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, superuser)

    resp = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "superuser"}, headers=_cookie(token))
    assert resp.status_code == 403


@pytest.mark.parametrize("to_role", ["guest", "admin"])
def test_a_non_member_answers_404_exactly_as_an_unknown_user(tmp_path: Path, to_role: str) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    pending = seed_user(hub, username="newcomer", role=Role.PENDING)
    token = seed_session(hub, admin)

    non_member = hub.client.post(f"/api/users/{pending.user_id}/role", json={"role": to_role}, headers=_cookie(token))
    unknown = hub.client.post("/api/users/usr_missing/role", json={"role": to_role}, headers=_cookie(token))

    assert (non_member.status_code, unknown.status_code) == (404, 404)
    assert {**non_member.json(), "instance": None} == {**unknown.json(), "instance": None}


def test_admin_demotes_a_guest_to_pending(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, admin)

    resp = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "pending"}, headers=_cookie(token))
    assert resp.status_code == 200
    assert resp.json()["role"] == "pending"


def test_superuser_granting_admin_from_pending_succeeds(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    superuser = seed_user(hub, username="root", role=Role.SUPERUSER)
    pending = seed_user(hub, username="newcomer", role=Role.PENDING)
    token = seed_session(hub, superuser)

    resp = hub.client.post(f"/api/users/{pending.user_id}/role", json={"role": "admin"}, headers=_cookie(token))
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"


def test_a_hub_administrators_grant_to_a_non_member_emits_one_user_role_changed_fact(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    superuser = seed_user(hub, username="root", role=Role.SUPERUSER)
    pending = seed_user(hub, username="newcomer", role=Role.PENDING)
    token = seed_session(hub, superuser)

    hub.client.post(f"/api/users/{pending.user_id}/role", json={"role": "guest"}, headers=_cookie(token))

    facts = hub.resolve_hub(AuthFactsService).list_recent()
    assert len(facts) == 1
    assert facts[0].kind == "user_role_changed"
    assert facts[0].actor == "root"
    assert facts[0].subject == "newcomer"
    assert facts[0].detail == f"none -> guest in {default_tenant(hub.engine)}"


def test_assign_role_404s_for_an_unknown_user(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    token = seed_session(hub, admin)

    resp = hub.client.post("/api/users/usr_missing/role", json={"role": "contributor"}, headers=_cookie(token))
    assert resp.status_code == 404


def test_assign_role_400s_for_an_unknown_role_string(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, admin)

    resp = hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "wizard"}, headers=_cookie(token))
    assert resp.status_code == 400


def test_each_role_change_emits_a_user_role_changed_fact(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    guest = seed_user(hub, username="grace", role=Role.GUEST)
    token = seed_session(hub, admin)

    hub.client.post(f"/api/users/{guest.user_id}/role", json={"role": "contributor"}, headers=_cookie(token))

    facts = hub.resolve_hub(AuthFactsService).list_recent()
    assert len(facts) == 1
    assert facts[0].kind == "user_role_changed"
    assert facts[0].actor == "ada"
    assert facts[0].subject == "grace"
    assert facts[0].detail == f"guest -> contributor in {default_tenant(hub.engine)}"


# --- auth.mode = "none" ----------------------------------------------------------


def test_the_listing_holds_the_request_tenants_members_alone(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="ada", role=Role.ADMIN)
    seed_user(hub, username="newcomer", role=Role.PENDING)
    other = hub.add_tenant("other")
    outsider = seed_user(hub, username="grace", role=Role.PENDING)
    seed_membership(hub.engine, other.tenant, outsider.user_id, Role.ADMIN)
    seed_membership(hub.engine, other.tenant, admin.user_id, Role.GUEST)
    token = seed_session(hub, admin)

    home = hub.client.get("/api/users", headers={**_cookie(token), TENANT_HEADER: default_tenant(hub.engine)})
    away = hub.client.get("/api/users", headers={**_cookie(token), TENANT_HEADER: other.tenant})

    assert [u["username"] for u in home.json()] == ["ada"]
    assert away.status_code == 403
    granted = hub.client.post(
        f"/api/users/{outsider.user_id}/role",
        json={"role": "guest"},
        headers={**_cookie(token), TENANT_HEADER: default_tenant(hub.engine)},
    )
    assert granted.status_code == 404


def test_users_api_is_inert_under_none_mode(tmp_path: Path) -> None:
    """Under ``none`` the route still answers, but there is no store-backed user to list."""
    hub = build_hub(tmp_path)  # auth_mode defaults to "none"
    resp = hub.client.get("/api/users")
    assert resp.status_code == 200
    assert resp.json() == []
