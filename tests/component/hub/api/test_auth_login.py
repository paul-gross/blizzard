"""``GET /api/auth/providers``, ``/{name}/authorize``, ``/{name}/callback``,
``POST /api/auth/logout`` (component tier).

Driven against the in-repo fake :class:`FakeOAuthProvider` — no network; the real HTTP
dance against the stub IdP is ``tests/service/``'s job."""

from __future__ import annotations

import signal
from dataclasses import replace
from pathlib import Path
from socket import socket
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import sqlalchemy as sa
from click.testing import CliRunner
from fastapi import FastAPI
from httpx2 import Response

from tests.support.config_inputs import init_hub
from tests.support.oauth_login_double import ADA, FakeOAuthProvider, known_ada, state_from_redirect
from tests.support.runner_client import UntimedTestClient
from tests.support.scaffolding import HubHarness, build_hub, hub_scoped
from winter_fleet.hub.auth.facts import AuthFactsService
from winter_fleet.hub.auth.models import ProviderIdentity
from winter_fleet.hub.auth.oauth.internal.factory import ProviderEntry
from winter_fleet.hub.auth.oauth.registry import OAuthProviderRegistry
from winter_fleet.hub.auth.service import AuthService
from winter_fleet.hub.cli import runtime
from winter_fleet.hub.config import AuthConfig, LoginThrottleConfig
from winter_fleet.hub.store import schema
from winter_fleet.wire import auth as auth_wire

# --- providers ------------------------------------------------------------------


def test_providers_lists_every_configured_provider(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github", display_name="GitHub", type="github")
    oidc = FakeOAuthProvider(name="oidc-co", display_name="Example SSO", type="oidc")
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github, "oidc-co": oidc})

    resp = hub.client.get("/api/auth/providers")
    assert resp.status_code == 200
    names = {p["name"]: p for p in resp.json()}
    assert names.keys() == {"github", "oidc-co"}
    assert names["github"] == {"name": "github", "display_name": "GitHub", "type": "github"}


def test_providers_is_empty_under_none_mode_even_if_configured(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(tmp_path, oauth_providers={"github": github})  # auth_mode defaults to "none"
    resp = hub.client.get("/api/auth/providers")
    assert resp.status_code == 200
    assert resp.json() == []


# --- authorize --------------------------------------------------------------------


def test_authorize_redirects_to_the_providers_authorize_url(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})

    resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    assert resp.status_code in (302, 307)
    assert resp.headers["location"].startswith("https://provider.example/github/authorize?state=")
    assert len(github.authorize_calls) == 1
    _state, redirect_uri = github.authorize_calls[0]
    assert redirect_uri.endswith("/api/auth/github/callback")


def test_authorize_404s_for_an_unknown_provider(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={})
    resp = hub.client.get("/api/auth/nope/authorize", follow_redirects=False)
    assert resp.status_code == 404
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["type"] == auth_wire.LOGIN_PROVIDER_UNKNOWN
    assert resp.json()["detail"] == "unknown provider 'nope'"


def test_authorize_404s_under_none_mode(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(tmp_path, oauth_providers={"github": github})
    resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    assert resp.status_code == 404
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["type"] == auth_wire.LOGIN_DISABLED
    assert resp.json()["detail"] == "login is not enabled"


# --- callback: the full dance ends in a resolving cookie ---------------------------


def test_full_dance_ends_with_a_session_cookie_and_a_working_me(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    github.codes["code1"] = ADA
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})
    known_ada(hub)

    authorize_resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])

    callback_resp = hub.client.get(f"/api/auth/github/callback?code=code1&state={state}", follow_redirects=False)
    assert callback_resp.status_code in (302, 307)
    assert "bz_session" in callback_resp.cookies

    me_resp = hub.client.get("/api/me")
    assert me_resp.status_code == 200
    body = me_resp.json()
    assert body["username"] == "ada"
    assert (body["role"], body["tenants"]) == (None, [])


def test_the_session_cookie_lives_for_the_configured_max_age(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    github.codes["code1"] = ADA
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github}, session_max_age_seconds=7200)
    known_ada(hub)
    state = state_from_redirect(
        hub.client.get("/api/auth/github/authorize", follow_redirects=False).headers["location"]
    )

    callback_resp = hub.client.get(f"/api/auth/github/callback?code=code1&state={state}", follow_redirects=False)

    assert "Max-Age=7200" in callback_resp.headers["set-cookie"]


def test_no_provider_token_is_ever_set_as_a_cookie(tmp_path: Path) -> None:
    """Only the session-id cookie is set — no provider access/refresh/id token."""
    github = FakeOAuthProvider(name="github")
    github.codes["code1"] = ADA
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})
    known_ada(hub)
    authorize_resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])

    callback_resp = hub.client.get(f"/api/auth/github/callback?code=code1&state={state}", follow_redirects=False)

    assert set(callback_resp.cookies.keys()) == {"bz_session"}


# --- linking rule -----------------------------------------------------------------


def _login(hub: HubHarness, provider: FakeOAuthProvider, code: str) -> None:
    authorize_resp = hub.client.get(f"/api/auth/{provider.name}/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])
    resp = hub.client.get(f"/api/auth/{provider.name}/callback?code={code}&state={state}", follow_redirects=False)
    assert resp.status_code in (302, 307), resp.text


#: Ada as GitHub reports her — a provider authoritative for every address it verifies.
_GITHUB_ADA = ProviderIdentity(
    subject="gh-1", handle="ada", email="ada@example.com", email_verified=True, emails_authoritative=True
)


def test_second_provider_login_with_same_verified_email_lands_on_the_same_user(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github", type="github")
    oidc = FakeOAuthProvider(name="oidc-co", type="oidc")
    github.codes["c1"] = _GITHUB_ADA
    oidc.codes["c2"] = ProviderIdentity(
        subject="oidc-1", handle="ada.lovelace", email="ada@example.com", email_verified=True, emails_authoritative=True
    )
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github, "oidc-co": oidc})
    ada = known_ada(hub)

    _login(hub, github, "c1")
    first_me = hub.client.get("/api/me").json()

    hub.client.cookies.clear()
    _login(hub, oidc, "c2")
    second_me = hub.client.get("/api/me").json()

    assert first_me["user_id"] == second_me["user_id"] == ada.user_id


@pytest.mark.parametrize(
    ("verified", "authoritative"),
    [(False, True), (True, False)],
    ids=["unverified-email", "provider-not-authoritative"],
)
def test_an_email_its_provider_does_not_vouch_for_never_merges(
    tmp_path: Path, verified: bool, authoritative: bool
) -> None:
    github = FakeOAuthProvider(name="github", type="github")
    oidc = FakeOAuthProvider(name="oidc-co", type="oidc")
    github.codes["c1"] = _GITHUB_ADA
    oidc.codes["c2"] = ProviderIdentity(
        subject="oidc-1",
        handle="ada2",
        email="ada@example.com",
        email_verified=verified,
        emails_authoritative=authoritative,
    )
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github, "oidc-co": oidc})
    ada = known_ada(hub)
    _login(hub, github, "c1")
    hub.client.cookies.clear()

    refused = _callback(hub, oidc, "c2")

    _assert_refused_invite_only(refused)
    assert [row.provider_name for row in _rows(hub, schema.identities)] == ["github"]
    assert [row.id for row in _rows(hub, schema.users)] == [ada.user_id]
    assert len(_rows(hub, schema.sessions)) == 1


def test_provider_handle_rename_refreshes_without_reminting(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github", type="github")
    github.codes["c1"] = _GITHUB_ADA
    github.codes["c2"] = ProviderIdentity(subject="gh-1", handle="ada-lovelace", email=None, email_verified=False)
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})
    known_ada(hub)

    _login(hub, github, "c1")
    first_me = hub.client.get("/api/me").json()

    hub.client.cookies.clear()
    _login(hub, github, "c2")
    second_me = hub.client.get("/api/me").json()

    assert first_me["user_id"] == second_me["user_id"]
    # The username is never re-derived on rename.
    assert first_me["username"] == second_me["username"]


# --- invite-only --------------------------------------------------------------------


def _callback(hub: HubHarness, provider: FakeOAuthProvider, code: str) -> Response:
    authorize_resp = hub.client.get(f"/api/auth/{provider.name}/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])
    return hub.client.get(f"/api/auth/{provider.name}/callback?code={code}&state={state}", follow_redirects=False)


def _rows(hub: HubHarness, table: sa.Table) -> list[sa.Row[Any]]:
    with hub.engine.connect() as conn:
        return list(conn.execute(hub_scoped(sa.select(table))).all())


def _assert_refused_invite_only(resp: Response) -> None:
    assert resp.status_code == 302, resp.text
    location = urlsplit(resp.headers["location"])
    assert (location.path, parse_qs(location.query)) == ("/login", {"refusal": ["invite_only"]})
    assert "bz_session" not in resp.cookies


@pytest.mark.parametrize(
    "stranger",
    [
        pytest.param(ADA, id="verified-email"),
        pytest.param(ProviderIdentity(subject="1", handle="ada", email=None, email_verified=False), id="no-email"),
    ],
)
def test_an_uninvited_first_sign_in_writes_nothing_and_lands_on_the_invite_only_refusal(
    tmp_path: Path, stranger: ProviderIdentity
) -> None:
    github = FakeOAuthProvider(name="github")
    github.codes["c1"] = stranger
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})

    refused = _callback(hub, github, "c1")

    _assert_refused_invite_only(refused)
    assert (_rows(hub, schema.users), _rows(hub, schema.identities), _rows(hub, schema.sessions)) == ([], [], [])
    assert hub.client.get("/api/me").status_code == 401


def test_the_configured_superuser_signs_in_without_an_invitation(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    github.codes["c1"] = ADA
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})
    hub.resolve_hub(AuthService).record_superuser_bootstrap(email="ada@example.com", claimed_user_id=None)

    _login(hub, github, "c1")

    me = hub.client.get("/api/me").json()
    assert (me["username"], me["hub_admin"]) == ("ada", True)


# --- bad state / failed exchange ---------------------------------------------------


def test_callback_rejects_a_bad_state_and_emits_a_login_failed_fact(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})

    resp = hub.client.get("/api/auth/github/callback?code=abc&state=never-minted", follow_redirects=False)
    assert resp.status_code == 400
    assert resp.json()["type"] == auth_wire.LOGIN_FAILED
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["instance"] == "/api/auth/github/callback"
    assert "never-minted" not in resp.text

    facts = hub.resolve_hub(AuthFactsService).list_recent()
    assert any(f.kind == "login_failed" for f in facts)


def test_callback_rejects_a_failed_exchange_and_emits_a_login_failed_fact(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})
    authorize_resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])

    resp = hub.client.get(f"/api/auth/github/callback?code=unknown-code&state={state}", follow_redirects=False)
    assert resp.status_code == 400
    assert resp.json()["type"] == auth_wire.LOGIN_FAILED


def test_callback_refuses_a_state_minted_for_a_different_provider(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    oidc = FakeOAuthProvider(name="oidc-co")
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github, "oidc-co": oidc})

    authorize_resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])

    resp = hub.client.get(f"/api/auth/oidc-co/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 400
    assert resp.json()["type"] == auth_wire.SSO_REFUSED
    assert resp.headers["content-type"] == "application/problem+json"
    assert state not in resp.text

    facts = hub.resolve_hub(AuthFactsService).list_recent()
    assert any(f.kind == "sso_refused" for f in facts)


def test_callback_state_is_single_use(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    github.codes["c1"] = ADA
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})
    known_ada(hub)
    authorize_resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])

    first = hub.client.get(f"/api/auth/github/callback?code=c1&state={state}", follow_redirects=False)
    assert first.status_code in (302, 307)

    second = hub.client.get(f"/api/auth/github/callback?code=c1&state={state}", follow_redirects=False)
    assert second.status_code == 400
    assert second.json()["type"] == auth_wire.LOGIN_FAILED


# --- logout -------------------------------------------------------------------


def test_logout_deletes_the_session_row_and_the_cookie_stops_resolving(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    github.codes["c1"] = ADA
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})
    known_ada(hub)
    authorize_resp = hub.client.get("/api/auth/github/authorize", follow_redirects=False)
    state = state_from_redirect(authorize_resp.headers["location"])
    hub.client.get(f"/api/auth/github/callback?code=c1&state={state}", follow_redirects=False)
    assert hub.client.get("/api/me").status_code == 200

    logout_resp = hub.client.post("/api/auth/logout")
    assert logout_resp.status_code == 204

    assert hub.client.get("/api/me").status_code == 401


def test_logout_is_a_no_op_with_no_session_presented(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={})
    resp = hub.client.post("/api/auth/logout")
    assert resp.status_code == 204


# --- throttling ---------------------------------------------------------------


def test_authorize_throttles_after_repeated_requests_from_one_ip(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(tmp_path, auth_mode="oauth", oauth_providers={"github": github})

    responses = [hub.client.get("/api/auth/github/authorize", follow_redirects=False) for _ in range(15)]
    throttled = next(response for response in responses if response.status_code == 429)
    assert throttled.headers["content-type"] == "application/problem+json"
    assert throttled.json()["type"] == auth_wire.LOGIN_THROTTLED
    assert throttled.json()["detail"] == "too many login attempts — try again shortly"


def _throttled_statuses(hub: HubHarness, calls: int) -> list[int]:
    return [hub.client.get("/api/auth/github/authorize", follow_redirects=False).status_code for _ in range(calls)]


def test_disabled_login_throttle_admits_every_call_and_warns_once_at_boot(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(
        tmp_path,
        auth_mode="oauth",
        oauth_providers={"github": github},
        login_throttle=LoginThrottleConfig(enabled=False),
    )
    at_boot = capsys.readouterr()
    assert (at_boot.out + at_boot.err).count("sign-ins are unthrottled") == 1

    assert 429 not in _throttled_statuses(hub, 40)
    after_requests = capsys.readouterr()
    assert "sign-ins are unthrottled" not in after_requests.out + after_requests.err


def test_login_throttle_capacity_is_configurable(tmp_path: Path) -> None:
    github = FakeOAuthProvider(name="github")
    hub = build_hub(
        tmp_path,
        auth_mode="oauth",
        oauth_providers={"github": github},
        login_throttle=LoginThrottleConfig(capacity=2),
    )

    assert _throttled_statuses(hub, 3)[2] == 429


def test_login_rebuilds_throttle_after_live_settings_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    github = FakeOAuthProvider(name="github")
    github.codes["admin"] = ADA

    def registry(*args: object, **kwargs: object) -> OAuthProviderRegistry:
        return OAuthProviderRegistry({"github": github})

    monkeypatch.setattr(ProviderEntry, "registry", registry)
    config = init_hub(tmp_path / "hub")
    config = replace(config, auth=AuthConfig(mode="oauth", superuser="ada@example.com"))
    config.config_path.write_text(config.to_toml())

    class TestServer:
        def __init__(self, app: FastAPI) -> None:
            self.app = app

        def handle_exit(self, signum: int, frame: object) -> None:
            pass

        def run(self, sockets: list[socket]) -> None:
            _exercise_hosted_throttle(self.app)

    def server(app: FastAPI, **kwargs: object) -> TestServer:
        return TestServer(app)

    monkeypatch.setattr(runtime, "build_early_shutdown_server", server)
    previous_handler = signal.getsignal(signal.SIGTERM)
    try:
        result = CliRunner().invoke(runtime.host, ["--dir", str(config.root), "--port", "0"])
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    assert result.exit_code == 0, repr(result.exception)


def _exercise_hosted_throttle(app: FastAPI) -> None:
    with UntimedTestClient(app) as client:
        authorize = client.get("/api/auth/github/authorize", follow_redirects=False)
        state = state_from_redirect(authorize.headers["location"])
        assert (
            client.get(f"/api/auth/github/callback?code=admin&state={state}", follow_redirects=False).status_code == 302
        )

        def edit(revision: int, key: str, value: int) -> None:
            response = client.patch(
                "/api/admin/settings", headers={"If-Match": str(revision)}, json={"set": {key: value}}
            )
            assert response.status_code == 200, response.text

        def statuses(calls: int) -> list[int]:
            return [client.get("/api/auth/github/authorize", follow_redirects=False).status_code for _ in range(calls)]

        initial = client.get("/api/admin/settings")
        assert initial.status_code == 200, initial.text
        revision = initial.json()["revision"]
        edit(revision, "auth.login_throttle.capacity", 1)
        assert statuses(2) == [307, 429]
        edit(revision + 1, "auth.login_throttle.capacity", 2)
        assert statuses(3) == [307, 307, 429]
        edit(revision + 2, "transcripts.record_max_bytes", 42)
        assert statuses(1) == [429]
