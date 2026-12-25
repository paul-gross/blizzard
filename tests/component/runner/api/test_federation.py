"""The runner's SSO federation bounce end to end, over the app's own TestClient — ``GET
/api/auth/login``, ``POST /api/auth/callback``, the three-tenant partition, the authless-under-none
fallback (component tier), and per-request declared-origin selection."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict, Unpack
from urllib.parse import parse_qs, urlparse

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from structlog.testing import capture_logs

import winter_fleet.foundation.assets as assets
from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import runner_base_url
from tests.support.runner_fakes import (
    FakeProvider,
    SqlAlchemyRunnerStore,
    registered_identity,
    runner_store_errors,
    single_workspace,
)
from tests.support.status_settings import fixed_status_settings
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.host_registration_state import HostRegistrationState
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.auth.session import CookieNames, SessionCookie
from winter_fleet.runner.config import DEFAULT_AUTH_SESSION_SECONDS, RunnerConfig
from winter_fleet.runner.harness.registry import HarnessRegistry
from winter_fleet.runner.hub.host_identity import HostIdentity, HostIdentityHolder, ICurrentHostIdentity
from winter_fleet.runner.hub.host_registration import (
    HostRegistrationHolder,
    HostRegistrationStatus,
    ICurrentHostRegistration,
)
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity, RunnerIdentityHolder
from winter_fleet.runner.status.view import RunnerStatusService
from winter_fleet.runner.store.schema import metadata
from winter_fleet.wire.auth import IDP_DISABLED

_KID = "hub-kid-1"
_RUNNER_ID = "runner-a"
_NAMES = CookieNames(_RUNNER_ID)
_SESSION_SECRET = b"federation-test-secret"
_TAILNET = "https://tailnet.example:8431"
_LOOPBACK = "http://127.0.0.1:8431"


@pytest.fixture(autouse=True)
def _runner_frontend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the served shell without depending on a checkout's generated frontend bundle."""
    directory = tmp_path / "static" / "runner"
    directory.mkdir(parents=True)
    (directory / "index.html").write_text("<app-root>runner shell</app-root>")
    monkeypatch.setattr(assets, "_STATIC_ROOT", directory.parent)


def _keypair() -> tuple[rsa.RSAPrivateKey, dict[str, str]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = _KID
    return private_key, jwk


class _ClientOptions(TypedDict, total=False):
    base_url: str
    client: tuple[str, int]


class _ClaimOverrides(TypedDict, total=False):
    aud: str
    jti: str
    role: str


def _sign(private_key: rsa.RSAPrivateKey, **claim_overrides: Unpack[_ClaimOverrides]) -> str:
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "sub": "usr_1",
        "username": "alice",
        "email": "alice@example.com",
        "role": "contributor",
        "aud": _RUNNER_ID,
        "jti": "jti-1",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=60)).timestamp()),
    }
    claims.update(claim_overrides)
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": _KID})


def _hub_client(*, oauth_enabled: bool, jwk: dict[str, str] | None = None) -> httpx2.Client:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/auth/jwks.json"
        if not oauth_enabled:
            return httpx2.Response(404, json={"type": IDP_DISABLED})
        return httpx2.Response(200, json={"keys": [jwk]})

    return httpx2.Client(transport=httpx2.MockTransport(handler), base_url="http://hub.example")


def _runner_paths(client: TestClient, *paths: str) -> tuple[str, ...]:
    """``paths`` under the prefix of the one runner ``client``'s app serves."""
    app = client.app
    assert isinstance(app, FastAPI)
    prefix = runner_base_url(app, "")
    return tuple(prefix + path for path in paths)


def _build_app(
    tmp_path: Path,
    *,
    oauth_enabled: bool,
    jwk: dict[str, str] | None = None,
    trusted_proxies: tuple[str, ...] = (),
    client_host: str | None = None,
    base_url: str | None = None,
    extra_public_urls: tuple[str, ...] = (),
    canonical_url: str = "https://runner-a.example",
    runner_id: str = _RUNNER_ID,
    runner_name: str | None = None,
    registered: bool = True,
    host_registration: HostRegistrationHolder | None = None,
    host_identity: HostIdentityHolder | None = None,
    session_seconds: int = DEFAULT_AUTH_SESSION_SECONDS,
    session_secret: bytes = b"",
) -> TestClient:
    name = runner_name or runner_id
    identity = registered_identity(runner_id, name) if registered else RunnerIdentityHolder()
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    metadata.create_all(engine)
    config = RunnerConfig(
        root=tmp_path,
        db_url=f"sqlite:///{tmp_path / 'runner.db'}",
        name=name,
        hub_url="http://hub.example",
        public_urls=tuple(url for url in (canonical_url, *extra_public_urls) if url),
        trusted_proxies=trusted_proxies,
        session_secret=session_secret,
        auth_session_seconds=session_seconds,
    )
    store = SqlAlchemyRunnerStore(engine, runner_store_errors())
    runner_status = RunnerStatusService(
        clock=SystemClock(),
        pause=store,
        daemon_liveness=store,
        lease_record=store,
        outbound=store,
        environments=store,
        asks=store,
        takeover=store,
        escalations=store,
        identity=identity,
        runner_name=name,
        home_workspace=lambda: "workspace-1",
        settings=fixed_status_settings(),
        hub_url=config.hub_url,
        workspaces=single_workspace(FakeProvider({})),
        harnesses=HarnessRegistry({}),  # unused by the two routes this test drives
    )
    app = create_runner_app(
        config,
        hub_http_client=_hub_client(oauth_enabled=oauth_enabled, jwk=jwk),
        store=store,
        services={
            RunnerStatusService | None: runner_status,
            ICurrentRunnerIdentity | None: identity,
            ICurrentHostRegistration: host_registration,
            ICurrentHostIdentity: host_identity,
        },
    )
    kwargs: _ClientOptions = {}
    if client_host is not None:
        kwargs["client"] = (client_host, 41000)
    # The canonical Host, so login bounces rather than rehoming; plain http, so no cookie is Secure.
    kwargs["base_url"] = base_url or "http://runner-a.example"
    return TestClient(app, **kwargs)


def test_the_web_surface_is_reachable_with_no_session_when_the_hub_runs_no_idp_surface(tmp_path: Path) -> None:
    client = _build_app(tmp_path, oauth_enabled=False)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "runner shell" in resp.text


def test_the_web_surface_bounces_to_login_when_the_hub_runs_an_idp_surface(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 307 or resp.status_code == 302
    assert resp.headers["location"].startswith("/api/auth/login?return_to=")


def test_the_worker_hook_lane_stays_ungated_over_tcp_even_with_the_idp_surface_active(tmp_path: Path) -> None:
    """The worker-hook lane stays reachable with no SSO session even under
    an oauth-mode hub, since workers call it over TCP and cannot SSO-bounce."""
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    heartbeat, asks, attachments = _runner_paths(
        client, "/api/heartbeat", "/api/leases/l1/asks", "/api/leases/l1/attachments"
    )
    assert client.post(heartbeat, json={}).status_code not in (401, 404)  # reaches the route, not the gate
    assert client.post(asks, json={"question": "?"}).status_code != 401
    assert client.post(attachments, json={"name": "n", "content": "c"}).status_code != 401


def test_the_human_lane_api_is_gated_401_over_tcp_under_oauth(tmp_path: Path) -> None:
    """The panel's own JSON reads are the human web lane: under an oauth-mode hub an
    unauthenticated TCP request is refused with ``401``, not served."""
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    for path in (
        *_runner_paths(client, "/api/facts", "/api/asks", "/api/runner", "/api/leases"),
        "/api/host/environments",
    ):
        assert client.get(path).status_code == 401, path


def test_the_human_lane_api_is_open_when_the_hub_runs_no_idp_surface(tmp_path: Path) -> None:
    """Under a ``none``-mode hub the runner's human surface is authless: the
    same reads reach their handler, never ``401``."""
    client = _build_app(tmp_path, oauth_enabled=False)
    for path in (
        *_runner_paths(client, "/api/facts", "/api/asks", "/api/runner", "/api/leases"),
        "/api/host/environments",
    ):
        assert client.get(path).status_code != 401, path


def test_login_redirects_to_the_hub_authorize_endpoint_with_this_runners_own_callback(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    resp = client.get("/api/auth/login?return_to=/api/host/environments", follow_redirects=False)
    assert resp.status_code == 307 or resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert location.path == "/api/auth/authorize"
    params = parse_qs(location.query)
    assert params["client"] == [_RUNNER_ID]
    assert params["redirect_uri"] == ["https://runner-a.example/api/auth/callback"]
    assert params["response_mode"] == ["form_post"]
    assert _NAMES.bounce_state in resp.cookies


def test_the_full_bounce_mints_a_runner_session_and_unlocks_the_web_surface(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)

    login_resp = client.get("/api/auth/login?return_to=/", follow_redirects=False)
    state = login_resp.cookies[_NAMES.bounce_state]
    client.cookies.set(_NAMES.bounce_state, state)
    client.cookies.set(_NAMES.bounce_return, "/")

    token = _sign(private_key, jti="jti-bounce-1")
    callback_resp = client.post(
        "/api/auth/callback",
        content=f"token={token}&state={state}",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert callback_resp.status_code == 303
    assert callback_resp.headers["location"] == "/"
    assert _NAMES.session in callback_resp.cookies

    client.cookies.set(_NAMES.session, callback_resp.cookies[_NAMES.session])
    gated = client.get("/")
    assert gated.status_code == 200


def test_a_state_mismatch_is_refused(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    client.cookies.set(_NAMES.bounce_state, "expected-state")
    token = _sign(private_key)
    resp = client.post(
        "/api/auth/callback",
        content=f"token={token}&state=wrong-state",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == 400


def test_a_replayed_jti_is_refused_at_the_callback(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    token = _sign(private_key, jti="jti-replay-1")

    client.cookies.set(_NAMES.bounce_state, "s1")
    first = client.post(
        "/api/auth/callback",
        content=f"token={token}&state=s1",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert first.status_code == 303

    client.cookies.set(_NAMES.bounce_state, "s2")
    second = client.post(
        "/api/auth/callback",
        content=f"token={token}&state=s2",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert second.status_code == 400


def test_a_token_without_exp_is_refused_at_the_callback(tmp_path: Path) -> None:
    """A token carrying no ``exp`` is refused: its ``jti`` would have no retention to hold it
    against a replay."""
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    claims = jwt.decode(_sign(private_key, jti="jti-no-exp"), options={"verify_signature": False})
    del claims["exp"]
    token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": _KID})

    client.cookies.set(_NAMES.bounce_state, "s1")
    resp = client.post(
        "/api/auth/callback",
        content=f"token={token}&state=s1",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert _NAMES.session not in resp.cookies


def _bounce_in(
    client: TestClient,
    private_key: rsa.RSAPrivateKey,
    *,
    jti: str,
    runner_id: str = _RUNNER_ID,
    role: str = "contributor",
) -> None:
    """Drive the full SSO bounce so ``client`` holds a live runner session cookie."""
    names = CookieNames(runner_id)
    login_resp = client.get("/api/auth/login?return_to=/", follow_redirects=False)
    state = login_resp.cookies[names.bounce_state]
    client.cookies.set(names.bounce_state, state)
    client.cookies.set(names.bounce_return, "/")
    token = _sign(private_key, jti=jti, aud=runner_id, role=role)
    callback_resp = client.post(
        "/api/auth/callback",
        content=f"token={token}&state={state}",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert callback_resp.status_code == 303
    client.cookies.set(names.session, callback_resp.cookies[names.session])


def test_logout_clears_the_session_and_the_next_visit_bounces(tmp_path: Path) -> None:
    """`POST /api/auth/logout` clears the runner session cookie: the served
    surface, reachable while the session was live, bounces to `GET /api/auth/login`
    again on the next visit, and the panel's JSON reads `401`."""
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    _bounce_in(client, private_key, jti="jti-logout-1")

    # The session is live: the served shell renders and the JSON API answers.
    assert client.get("/").status_code == 200
    assert client.get("/api/host/environments").status_code != 401

    logout_resp = client.post("/api/auth/logout")
    assert logout_resp.status_code == 204
    # The response clears the session cookie (empty value, immediate expiry); mirror that on
    # the test client's jar before the next visit.
    set_cookie = logout_resp.headers["set-cookie"]
    assert f"{_NAMES.session}=" in set_cookie and "Max-Age=0" in set_cookie
    client.cookies.delete(_NAMES.session)

    bounce = client.get("/", follow_redirects=False)
    assert bounce.status_code in (302, 307)
    assert bounce.headers["location"].startswith("/api/auth/login?return_to=")
    assert client.get("/api/host/environments").status_code == 401


def test_logout_is_a_harmless_no_op_without_a_session(tmp_path: Path) -> None:
    """Logout cannot itself require a live session — clearing an absent cookie is a
    204 no-op, mirroring the hub's own public logout."""
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    assert client.post("/api/auth/logout").status_code == 204


def test_session_read_reports_the_signed_in_username_under_oauth(tmp_path: Path) -> None:
    """`GET /api/auth/session` reports the signed-in hub username once a session is established."""
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    _bounce_in(client, private_key, jti="jti-session-1")

    resp = client.get("/api/auth/session")
    assert resp.status_code == 200
    assert resp.json() == {"auth_enabled": True, "username": "alice", "superuser": False}


def test_session_read_reports_a_superuser_session_under_oauth(tmp_path: Path) -> None:
    """A signed-in session whose resolved role is superuser reads `superuser` true."""
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    _bounce_in(client, private_key, jti="jti-session-su", role="superuser")

    resp = client.get("/api/auth/session")
    assert resp.status_code == 200
    assert resp.json() == {"auth_enabled": True, "username": "alice", "superuser": True}


def test_session_read_reports_no_username_without_a_session_under_oauth(tmp_path: Path) -> None:
    """Self-resolving, never `401`: under oauth with no session the read still answers
    200, reporting the surface is gated (`auth_enabled`) but no one is signed in."""
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    resp = client.get("/api/auth/session")
    assert resp.status_code == 200
    assert resp.json() == {"auth_enabled": True, "username": None, "superuser": False}


def test_session_read_reports_authless_under_a_none_mode_hub(tmp_path: Path) -> None:
    """Under a `none`-mode hub the surface is authless — `auth_enabled` false — so the
    panel renders neither the username nor the logout control."""
    client = _build_app(tmp_path, oauth_enabled=False)
    resp = client.get("/api/auth/session")
    assert resp.status_code == 200
    assert resp.json() == {"auth_enabled": False, "username": None, "superuser": True}


# --- forwarded-header trust behind a reverse proxy --------------------

_PROXY_IP = "10.0.0.4"
_DIRECT_IP = "203.0.113.9"


def _bounce_callback(client: TestClient, private_key: rsa.RSAPrivateKey, *, headers: dict[str, str]):
    """Run the SSO callback leg with a valid round-tripped state and token, returning
    the response so a test can inspect the minted session cookie's attributes."""
    client.cookies.set(_NAMES.bounce_state, "s-fwd")
    token = _sign(private_key, jti="jti-fwd-1")
    return client.post(
        "/api/auth/callback",
        content=f"token={token}&state=s-fwd",
        headers={"content-type": "application/x-www-form-urlencoded", **headers},
        follow_redirects=False,
    )


def test_callback_mints_a_secure_cookie_on_forwarded_proto_https_from_a_trusted_proxy(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, trusted_proxies=(_PROXY_IP,), client_host=_PROXY_IP)
    resp = _bounce_callback(client, private_key, headers={"x-forwarded-proto": "https"})
    assert resp.status_code == 303
    set_cookie = resp.headers["set-cookie"]
    assert f"{_NAMES.session}=" in set_cookie
    assert "Secure" in set_cookie


def test_callback_ignores_forwarded_proto_from_an_unlisted_peer(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, trusted_proxies=(_PROXY_IP,), client_host=_DIRECT_IP)
    resp = _bounce_callback(client, private_key, headers={"x-forwarded-proto": "https"})
    assert resp.status_code == 303
    assert "Secure" not in resp.headers["set-cookie"]


def test_callback_ignores_forwarded_proto_with_no_trusted_proxies_configured(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, client_host=_PROXY_IP)  # empty default
    resp = _bounce_callback(client, private_key, headers={"x-forwarded-proto": "https"})
    assert resp.status_code == 303
    assert "Secure" not in resp.headers["set-cookie"]


@pytest.mark.parametrize("seconds", [DEFAULT_AUTH_SESSION_SECONDS, 600])
def test_callback_lasts_the_session_its_configured_session_seconds(tmp_path: Path, seconds: int) -> None:
    private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, session_seconds=seconds, session_secret=_SESSION_SECRET)
    resp = _bounce_callback(client, private_key, headers={})
    assert resp.status_code == 303
    assert f"Max-Age={seconds}" in resp.headers["set-cookie"]
    session = SessionCookie(_SESSION_SECRET).read(resp.cookies[_NAMES.session], now=datetime.now(UTC))
    assert session is not None
    assert session.expires_at - session.issued_at == timedelta(seconds=seconds)


# The bounce cookies' SameSite/Secure policy, asserted on the Set-Cookie headers.


def _bounce_set_cookie_headers(resp: httpx2.Response) -> str:
    return " | ".join(v for k, v in resp.headers.items() if k.lower() == "set-cookie")


def test_bounce_cookies_are_samesite_none_secure_on_a_loopback_runner(tmp_path: Path) -> None:
    """A loopback runner's bounce cookies are `SameSite=None` and `Secure`."""
    _private_key, jwk = _keypair()
    client = _build_app(
        tmp_path, oauth_enabled=True, jwk=jwk, extra_public_urls=(_LOOPBACK,), base_url="http://127.0.0.1:8431"
    )
    resp = client.get("/api/auth/login", follow_redirects=False)
    header = _bounce_set_cookie_headers(resp)
    assert _NAMES.bounce_state in header
    assert "samesite=none" in header.lower()
    assert "secure" in header.lower()


def test_bounce_cookies_are_samesite_none_secure_over_https(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, base_url="https://runner-a.example")
    resp = client.get("/api/auth/login", follow_redirects=False)
    header = _bounce_set_cookie_headers(resp)
    assert "samesite=none" in header.lower()
    assert "secure" in header.lower()


def test_bounce_cookies_stay_lax_on_a_plain_http_non_loopback_runner(tmp_path: Path) -> None:
    """On a plain-http, non-loopback origin the bounce cookies are `SameSite=Lax` with no `Secure`."""
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, base_url="http://runner-a.example")
    resp = client.get("/api/auth/login", follow_redirects=False)
    header = _bounce_set_cookie_headers(resp).lower()
    assert _NAMES.bounce_state in header
    assert "samesite=lax" in header
    assert "secure" not in header


# --- Multi-origin callback selection ------------------------------


def test_login_presents_the_declared_origin_the_browser_actually_reached(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, extra_public_urls=(_TAILNET,), base_url=_TAILNET)
    resp = client.get("/api/auth/login", follow_redirects=False)
    params = parse_qs(urlparse(resp.headers["location"]).query)
    assert params["redirect_uri"] == [f"{_TAILNET}/api/auth/callback"]


def test_login_presents_each_declared_origin_to_the_browser_that_reached_it(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    for origin in (_TAILNET, _LOOPBACK, "https://runner-a.example"):
        client = _build_app(
            tmp_path,
            oauth_enabled=True,
            jwk=jwk,
            extra_public_urls=(_TAILNET, _LOOPBACK),
            base_url=origin,
        )
        resp = client.get("/api/auth/login", follow_redirects=False)
        params = parse_qs(urlparse(resp.headers["location"]).query)
        assert params["redirect_uri"] == [f"{origin}/api/auth/callback"], origin


def test_login_rehomes_an_undeclared_loopback_alias_before_setting_bounce_cookies(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(
        tmp_path, oauth_enabled=True, jwk=jwk, extra_public_urls=(_LOOPBACK,), base_url="http://localhost:8431"
    )
    with capture_logs() as logs:
        resp = client.get("/api/auth/login?return_to=/board", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "https://runner-a.example/api/auth/login?return_to=%2Fboard&rehomed=true"
    assert _NAMES.bounce_state not in _bounce_set_cookie_headers(resp)
    warned = [entry for entry in logs if entry["log_level"] == "warning"]
    assert [(entry["arrived_host"], entry["rehoming_to"]) for entry in warned] == [
        ("localhost:8431", "https://runner-a.example")
    ]


def test_the_rehomed_login_bounces_from_the_canonical_origin_with_its_callback(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, base_url="http://localhost:8431")
    rehome = client.get("/api/auth/login?return_to=/board", follow_redirects=False)
    with capture_logs() as logs:
        resp = client.get(rehome.headers["location"], follow_redirects=False)
    location = urlparse(resp.headers["location"])
    assert location.path == "/api/auth/authorize"
    assert parse_qs(location.query)["redirect_uri"] == ["https://runner-a.example/api/auth/callback"]
    assert _NAMES.bounce_state in _bounce_set_cookie_headers(resp)
    assert not [entry for entry in logs if entry["log_level"] == "warning"]


def test_login_does_not_rehome_when_no_origin_is_declared(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, canonical_url="", base_url="http://localhost:8431")
    resp = client.get("/api/auth/login", follow_redirects=False)
    assert urlparse(resp.headers["location"]).path == "/api/auth/authorize"


def test_rehoming_carries_only_a_safe_return_to(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, base_url="http://localhost:8431")
    resp = client.get("/api/auth/login?return_to=//evil.example", follow_redirects=False)
    assert resp.headers["location"] == "https://runner-a.example/api/auth/login?return_to=%2F&rehomed=true"


def test_a_rehomed_login_on_an_unmatched_host_falls_back_to_the_canonical_origin(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(
        tmp_path,
        oauth_enabled=True,
        jwk=jwk,
        extra_public_urls=(_TAILNET,),
        base_url="https://evil.example",
    )
    resp = client.get("/api/auth/login?rehomed=true", follow_redirects=False)
    params = parse_qs(urlparse(resp.headers["location"]).query)
    assert params["redirect_uri"] == ["https://runner-a.example/api/auth/callback"]


def test_a_declared_https_origin_keeps_its_scheme_when_the_proxy_forwards_cleartext(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(
        tmp_path,
        oauth_enabled=True,
        jwk=jwk,
        extra_public_urls=(_TAILNET,),
        base_url="http://tailnet.example:8431",  # cleartext hop from the proxy
    )
    resp = client.get("/api/auth/login", follow_redirects=False)
    params = parse_qs(urlparse(resp.headers["location"]).query)
    assert params["redirect_uri"] == [f"{_TAILNET}/api/auth/callback"]


def test_bounce_cookies_are_samesite_none_secure_on_a_proxied_declared_https_origin(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(
        tmp_path,
        oauth_enabled=True,
        jwk=jwk,
        extra_public_urls=(_TAILNET,),
        base_url="http://tailnet.example:8431",
        trusted_proxies=(_PROXY_IP,),
        client_host=_PROXY_IP,
    )
    resp = client.get("/api/auth/login", follow_redirects=False, headers={"x-forwarded-proto": "https"})
    header = _bounce_set_cookie_headers(resp).lower()
    assert _NAMES.bounce_state in header
    assert "samesite=none" in header
    assert "secure" in header


def test_a_proxied_origin_without_trusted_proxies_still_falls_back_to_lax(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(
        tmp_path,
        oauth_enabled=True,
        jwk=jwk,
        extra_public_urls=(_TAILNET,),
        base_url="http://tailnet.example:8431",
        client_host=_PROXY_IP,  # no trusted_proxies configured
    )
    resp = client.get("/api/auth/login", follow_redirects=False, headers={"x-forwarded-proto": "https"})
    header = _bounce_set_cookie_headers(resp).lower()
    assert "samesite=lax" in header


def test_declaring_no_extra_origins_presents_the_canonical_callback_unchanged(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk)
    resp = client.get("/api/auth/login", follow_redirects=False)
    params = parse_qs(urlparse(resp.headers["location"]).query)
    assert params["redirect_uri"] == ["https://runner-a.example/api/auth/callback"]


def test_a_proxy_that_rewrites_host_falls_back_and_is_not_silent(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(
        tmp_path,
        oauth_enabled=True,
        jwk=jwk,
        extra_public_urls=(_TAILNET,),
        base_url="http://127.0.0.1:8431",  # nginx's default Host: $proxy_host, not the browser's
        trusted_proxies=(_PROXY_IP,),
        client_host=_PROXY_IP,
    )
    with capture_logs() as logs:
        resp = client.get(
            "/api/auth/login?rehomed=true", follow_redirects=False, headers={"x-forwarded-proto": "https"}
        )
    params = parse_qs(urlparse(resp.headers["location"]).query)
    assert params["redirect_uri"] == ["https://runner-a.example/api/auth/callback"]
    warned = [entry for entry in logs if entry["log_level"] == "warning"]
    assert warned
    assert warned[0]["arrived_host"] == "127.0.0.1:8431"
    assert _TAILNET in warned[0]["declared"]


def test_a_runner_id_outside_the_cookie_name_token_set_still_yields_valid_names() -> None:
    names = CookieNames('runner a/1;x=é,"')
    for name in (names.session, names.bounce_state, names.bounce_return):
        assert re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", name)


def test_two_runners_mint_differently_named_session_cookies_and_ignore_each_others(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    client_a = _build_app(tmp_path / "a", oauth_enabled=True, jwk=jwk)
    client_b = _build_app(tmp_path / "b", oauth_enabled=True, jwk=jwk, runner_id="runner-b")
    names_b = CookieNames("runner-b")
    assert names_b.session != _NAMES.session

    _bounce_in(client_a, private_key, jti="jti-ns-a")
    cookie_a = next(c.value for c in client_a.cookies.jar if c.name == _NAMES.session)
    assert cookie_a is not None
    # Runner B ignores A's cookie, even replayed under A's name.
    client_b.cookies.set(_NAMES.session, cookie_a)
    assert client_b.get("/api/host/environments").status_code == 401
    # Nor does A's session value authenticate when presented under B's name.
    client_b.cookies.clear()
    client_b.cookies.set(names_b.session, cookie_a)
    assert client_b.get("/api/host/environments").status_code == 401


def test_two_same_host_runners_sharing_a_name_stay_signed_in_through_one_cookie_jar(tmp_path: Path) -> None:
    """A browser keys a host's cookies by name alone, ignoring the port: a later cookie of the same
    name replaces the earlier one, so each runner's cookies must be named apart by its id."""
    private_key, jwk = _keypair()
    ids = ("rn_01AAAAAAAAAAAAAAAAAAAAAAAA", "rn_01BBBBBBBBBBBBBBBBBBBBBBBB")
    clients: list[TestClient] = []
    for runner_id in ids:
        (tmp_path / runner_id).mkdir()
        client = _build_app(
            tmp_path / runner_id, oauth_enabled=True, jwk=jwk, runner_id=runner_id, runner_name="runner-local"
        )
        _bounce_in(client, private_key, jti=f"jti-{runner_id}", runner_id=runner_id)
        clients.append(client)
    jar = {cookie.name: cookie.value for client in clients for cookie in client.cookies.jar}
    for client in clients:
        client.cookies.clear()
        for name, value in jar.items():
            assert value is not None
            client.cookies.set(name, value)
    assert [client.get("/api/host/environments").status_code for client in clients] == [200, 200]


def test_before_its_first_registration_a_runner_reads_no_session_and_sign_in_waits(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, registered=False)
    client.cookies.set(_NAMES.session, "any")
    assert client.get("/api/host/environments").status_code == 401
    assert client.get("/api/auth/login", follow_redirects=False).status_code == 503
    assert client.post("/api/auth/logout").status_code == 204


_HOST_ID = "hs_01HOSTHOSTHOSTHOSTHOSTHOST"


def _registered_host(state: HostRegistrationState) -> tuple[HostRegistrationHolder, HostIdentityHolder]:
    identity = HostIdentityHolder(HostIdentity(host_id=_HOST_ID, tenant_id="tn_1", registered_at=datetime.now(UTC)))
    return HostRegistrationHolder(HostRegistrationStatus(state=state)), identity


def test_a_registered_host_signs_in_as_its_host_id_for_client_audience_and_cookie_names(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    registration, identity = _registered_host(HostRegistrationState.REGISTERED)
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, host_registration=registration, host_identity=identity)

    host_names = CookieNames(_HOST_ID)
    login = client.get("/api/auth/login?return_to=/", follow_redirects=False)
    assert parse_qs(urlparse(login.headers["location"]).query)["client"] == [_HOST_ID]
    state = login.cookies[host_names.bounce_state]
    # A token addressed to the first runner is refused: the audience is the host.
    client.cookies.set(host_names.bounce_state, state)
    refused = client.post(
        "/api/auth/callback",
        content=f"token={_sign(private_key, jti='jti-runner-aud')}&state={state}",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert host_names.session not in refused.cookies

    client.cookies.clear()
    _bounce_in(client, private_key, jti="jti-host", runner_id=_HOST_ID)
    assert client.get("/api/host/environments").status_code == 200
    # The first runner's cookie name authenticates nothing on a registered host.
    session = next(c.value for c in client.cookies.jar if c.name == host_names.session)
    assert session is not None
    client.cookies.clear()
    client.cookies.set(_NAMES.session, session)
    assert client.get("/api/host/environments").status_code == 401


@pytest.mark.parametrize(
    "state", [HostRegistrationState.REFUSED, HostRegistrationState.NO_HOSTS, HostRegistrationState.VERSION_REFUSED]
)
def test_a_registered_host_offers_no_sign_in_until_its_latest_report_is_answered_as_itself(
    tmp_path: Path, state: HostRegistrationState
) -> None:
    private_key, jwk = _keypair()
    registration, identity = _registered_host(HostRegistrationState.REGISTERED)
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, host_registration=registration, host_identity=identity)
    _bounce_in(client, private_key, jti="jti-before", runner_id=_HOST_ID)

    registration.hold(HostRegistrationStatus(state=state))
    assert client.get("/api/auth/login", follow_redirects=False).status_code == 503
    assert client.get("/api/host/environments").status_code == 401

    registration.hold(HostRegistrationStatus(state=HostRegistrationState.REGISTERED))
    assert client.get("/api/host/environments").status_code == 200


@pytest.mark.parametrize("state", [HostRegistrationState.PENDING, HostRegistrationState.UNREACHABLE])
def test_a_registered_host_reads_sessions_under_its_recorded_identity_before_an_answer_and_while_unreachable(
    tmp_path: Path, state: HostRegistrationState
) -> None:
    private_key, jwk = _keypair()
    registration, identity = _registered_host(HostRegistrationState.REGISTERED)
    client = _build_app(tmp_path, oauth_enabled=True, jwk=jwk, host_registration=registration, host_identity=identity)
    _bounce_in(client, private_key, jti="jti-before", runner_id=_HOST_ID)

    registration.hold(HostRegistrationStatus(state=state))
    assert client.get("/api/auth/login", follow_redirects=False).status_code == 503
    assert client.get("/api/host/environments").status_code == 200


def test_a_registered_host_with_no_recorded_identity_offers_no_sign_in(tmp_path: Path) -> None:
    _private_key, jwk = _keypair()
    registration = HostRegistrationHolder.for_host(registered=True)
    client = _build_app(
        tmp_path, oauth_enabled=True, jwk=jwk, host_registration=registration, host_identity=HostIdentityHolder()
    )
    assert client.get("/api/auth/login", follow_redirects=False).status_code == 503


def test_an_unregistered_host_keeps_its_first_runner_as_the_sign_in_client(tmp_path: Path) -> None:
    private_key, jwk = _keypair()
    client = _build_app(
        tmp_path,
        oauth_enabled=True,
        jwk=jwk,
        host_registration=HostRegistrationHolder.for_host(registered=False),
        host_identity=HostIdentityHolder(),
    )
    login = client.get("/api/auth/login?return_to=/", follow_redirects=False)
    assert parse_qs(urlparse(login.headers["location"]).query)["client"] == [_RUNNER_ID]
    _bounce_in(client, private_key, jti="jti-unregistered")
    assert client.get("/api/host/environments").status_code == 200
