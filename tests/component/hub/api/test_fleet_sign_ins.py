"""``POST /api/fleet/sign-ins/confirm`` — a runner or host asks whether a person it signed in may still be signed in.

The credential's tenant decides: a member holding ``fleet:view`` across it is confirmed with their current verbs, and
anyone else is answered ``sign-in-ended`` alike. A refused credential is never ``sign-in-ended``."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from tests.support.hub_request_auth import bearer
from tests.support.scaffolding import (
    HubHarness,
    TenantHarness,
    build_hub,
    seed_grant,
    seed_membership,
    seed_runner,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Role
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.runners.host import (
    HostAddition,
    HostLifecycleFact,
    HostTokenRotation,
    IReadHostRegistry,
    IWriteHostRegistry,
)
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, IWriteRunnerRegistry
from winter_fleet.wire import auth as auth_wire
from winter_fleet.wire import host as host_wire
from winter_fleet.wire import runner as runner_wire
from winter_fleet.wire.sign_in import SIGN_IN_ENDED

_PATH = "/api/fleet/sign-ins/confirm"
_RUNNER = "bravo-runner"
_HOST = "hs_bravo"
_HOST_TOKEN = "test-host-token-bravo"


def _bravo(hub: HubHarness) -> tuple[TenantHarness, dict[str, str]]:
    """A second tenant holding a runner and a host, and the bearer each holds, by kind."""
    bravo = hub.add_tenant("bravo")
    runner_token = seed_runner(bravo, _RUNNER)
    hosts = cast(IWriteHostRegistry, bravo.default_adapter(IReadHostRegistry))
    hosts.add(HostAddition(_HOST, "host-bravo", TokenHash(_HOST_TOKEN).hex, at=hub.clock.now(), by="op"))
    return bravo, {"runner": runner_token, "host": _HOST_TOKEN}


def _confirm(hub: HubHarness, token: str, user_id: str) -> Response:
    return hub.client.post(_PATH, json={"user_id": user_id}, headers=bearer(token))


@pytest.mark.parametrize("kind", ["runner", "host"])
def test_a_tenant_wide_member_is_confirmed_with_their_current_verbs(tmp_path: Path, kind: str) -> None:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    bravo, tokens = _bravo(hub)
    ada = seed_user(hub, username="ada", role=Role.ADMIN)
    seed_membership(hub.engine, bravo.tenant, ada.user_id, Role.GUEST)

    resp = _confirm(hub, tokens[kind], ada.user_id)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"username": "ada", "role": "guest", "verbs": ["fleet:view"]}


@pytest.mark.parametrize("kind", ["runner", "host"])
def test_a_person_whose_grant_is_gone_of_another_tenant_or_unknown_is_answered_sign_in_ended_alike(
    tmp_path: Path, kind: str
) -> None:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    bravo, tokens = _bravo(hub)
    gone = seed_user(hub, username="gone", role=Role.GUEST)
    seed_membership(hub.engine, bravo.tenant, gone.user_id, Role.CONTRIBUTOR)
    assert _confirm(hub, tokens[kind], gone.user_id).status_code == 200
    seed_grant(hub.engine, bravo.tenant, gone.user_id, None, None, at=hub.clock.now())
    elsewhere = seed_user(hub, username="elsewhere", role=Role.ADMIN)

    answers = [_confirm(hub, tokens[kind], user_id) for user_id in (gone.user_id, elsewhere.user_id, "usr_nobody")]

    assert {(r.status_code, r.text) for r in answers} == {(403, answers[0].text)}
    body = answers[0].json()
    assert (body["type"], body["instance"]) == (SIGN_IN_ENDED, _PATH)
    assert answers[0].headers["content-type"] == "application/problem+json"


def test_a_retired_runner_is_refused_as_retired_never_sign_in_ended(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    bravo, tokens = _bravo(hub)
    ada = seed_user(hub, username="ada", role=Role.GUEST)
    seed_membership(hub.engine, bravo.tenant, ada.user_id, Role.GUEST)
    runners = cast(IWriteRunnerRegistry, bravo.default_adapter(IReadRunnerRegistry))
    runners.record_lifecycle(_RUNNER, retired=True, at=hub.clock.now(), by="op", expected_lifecycle=0)

    resp = _confirm(hub, tokens["runner"], ada.user_id)

    assert (resp.status_code, resp.json()["type"]) == (403, runner_wire.RUNNER_RETIRED)


def test_a_retired_host_is_refused_as_retired_never_sign_in_ended(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    bravo, _ = _bravo(hub)
    ada = seed_user(hub, username="ada", role=Role.GUEST)
    seed_membership(hub.engine, bravo.tenant, ada.user_id, Role.GUEST)
    hosts = cast(IWriteHostRegistry, bravo.default_adapter(IReadHostRegistry))
    hosts.record_retirement(
        HostLifecycleVersion(_HOST, 0),
        fact=HostLifecycleFact(_HOST, True, hub.clock.now(), "op"),
        at=hub.clock.now(),
        by="op",
    )
    # An enrollment that raced the retirement: its token still names the retired host.
    hosts.rotate_token(HostTokenRotation(_HOST, TokenHash("raced-token").hex, at=hub.clock.now(), by="op"))

    resp = _confirm(hub, "raced-token", ada.user_id)

    assert (resp.status_code, resp.json()["type"]) == (403, host_wire.HOST_RETIRED)


def test_a_revoked_runner_token_is_refused_with_401(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    _bravo(hub)
    old = seed_runner(hub, "runner-a")
    admin = seed_user(hub, username="root", role=Role.ADMIN)
    rotated = hub.client.post(
        "/api/runners/runner-a/enrollments", headers={"Cookie": f"bz_session={seed_session(hub, admin)}"}
    )
    assert rotated.status_code == 201, rotated.text

    resp = _confirm(hub, old, admin.user_id)

    assert (resp.status_code, resp.json()["type"]) == (401, auth_wire.AUTHENTICATION_REVOKED)


def test_a_revoked_host_token_is_refused_with_401(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    bravo, tokens = _bravo(hub)
    hosts = cast(IWriteHostRegistry, bravo.default_adapter(IReadHostRegistry))
    hosts.revoke_token(_HOST, at=hub.clock.now(), by="op")

    resp = _confirm(hub, tokens["host"], "usr_nobody")

    assert (resp.status_code, resp.json()["type"]) == (401, auth_wire.AUTHENTICATION_REVOKED)


def test_no_credential_is_refused_with_401(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)

    assert hub.app is not None

    resp = TestClient(hub.app).post(_PATH, json={"user_id": "usr_nobody"})

    assert (resp.status_code, resp.json()["type"]) == (401, auth_wire.AUTHENTICATION_REQUIRED)
