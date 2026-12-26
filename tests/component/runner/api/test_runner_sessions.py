"""The host checks each person signed in to its pages with the hub again (component tier): the app's own TestClient
over a real store, a scripted hub answering ``POST /api/fleet/sign-ins/confirm``, and a clock the test moves — no
sleeps. Outage windows on a registered and an unregistered host, a restart with the hub stopped, a refused person and a
retired credential, a burst and an outage's one wait, the live stream, and a hub, token and session from before."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from starlette.requests import Request

import winter_fleet.foundation.assets as assets
from tests.support.config_inputs import create_runner_app
from tests.support.runner_fakes import registered_identity
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.host_registration_state import HostRegistrationState
from winter_fleet.foundation.registry.scopes import Resolver
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.api.app_roles import SessionSecret
from winter_fleet.runner.api.events import while_signed_in
from winter_fleet.runner.api.federation import FederationSettings, HumanLane
from winter_fleet.runner.auth.hub_auth_mode import IHubAuthMode
from winter_fleet.runner.auth.internal.http_sign_in_confirmer import CONFIRM_PATH, ISignInCredential
from winter_fleet.runner.auth.session import CookieNames
from winter_fleet.runner.auth.sign_in_checks import (
    ASK_FIRST,
    FRESH,
    GRACE,
    RETRY,
    IBackground,
    IHubAnswers,
    SignInChecks,
    ThreadBackground,
)
from winter_fleet.runner.composition import host_hub_answers
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.events.broker import EventBroker
from winter_fleet.runner.hub.host_identity import HostIdentity, HostIdentityHolder, ICurrentHostIdentity
from winter_fleet.runner.hub.host_registration import (
    HostRegistrationHolder,
    HostRegistrationStatus,
    ICurrentHostRegistration,
)
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity
from winter_fleet.runner.store.schema import metadata
from winter_fleet.wire.sign_in import SIGN_IN_ENDED

_KID = "hub-kid-1"
_RUNNER_ID = "runner-a"
_HOST_ID = "hs_host"
_USER = "usr_1"
_SECRET = base64.b64encode(b"s" * 32)
_PAGE = "/api/host/environments"


@pytest.fixture(autouse=True)
def _runner_frontend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "static" / "runner"
    directory.mkdir(parents=True)
    (directory / "index.html").write_text("<app-root>runner shell</app-root>")
    monkeypatch.setattr(assets, "_STATIC_ROOT", directory.parent)


def _confirmed(role: str = "guest", verbs: tuple[str, ...] = ("fleet:view",)) -> httpx2.Response:
    return httpx2.Response(200, json={"username": "alice", "role": role, "verbs": list(verbs)})


def _ended() -> httpx2.Response:
    return httpx2.Response(
        403,
        json={"type": SIGN_IN_ENDED, "title": "Sign-in ended", "status": 403, "detail": "ended"},
        headers={"content-type": "application/problem+json"},
    )


def _retired() -> httpx2.Response:
    return httpx2.Response(403, json={"type": "urn:blizzard:problem:host-retired", "status": 403, "title": "Retired"})


def _unreachable() -> httpx2.Response:
    raise httpx2.ConnectError("the hub is stopped")


@dataclass
class _Hub:
    """The scripted hub: its signing key and JWKS, and the confirm route's answer, counting each ask."""

    private_key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    answer: Callable[[], httpx2.Response] = _confirmed
    asks: int = 0
    credentials: list[str | None] = field(default_factory=list[str | None])

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/auth/jwks.json":
            jwk = json.loads(RSAAlgorithm.to_jwk(self.private_key.public_key()))
            return httpx2.Response(200, json={"keys": [{**jwk, "kid": _KID}]})
        assert request.url.path == CONFIRM_PATH
        assert json.loads(request.content) == {"user_id": _USER}
        self.asks += 1
        self.credentials.append(request.headers.get("authorization"))
        return self.answer()

    def token(self, *, now: datetime, aud: str, jti: str, verbs: tuple[str, ...] | None = ("fleet:view",)) -> str:
        claims: dict[str, object] = {
            "sub": _USER,
            "username": "alice",
            "role": "guest",
            "aud": aud,
            "jti": jti,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=60)).timestamp()),
        }
        if verbs is not None:
            claims["verbs"] = list(verbs)
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": _KID})


class _Credential:
    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer host-token"}


class _Timers:
    """The timers an outage's re-tests wait on, which run as the test moves the clock past them."""

    def __init__(self) -> None:
        self.waiting: list[tuple[timedelta, Callable[[], None]]] = []

    def later(self, delay: timedelta, task: Callable[[], None]) -> None:
        self.waiting.append((delay, task))

    def advance(self, clock: FixedClock, by: timedelta) -> None:
        """Move ``clock`` on ``by``, stopping at each timer on the way to run it."""
        while self.waiting:
            index = min(range(len(self.waiting)), key=lambda i: self.waiting[i][0])
            step, task = self.waiting[index]
            if step > by:
                break
            del self.waiting[index]
            self._pass(clock, step)
            by -= step
            task()
        self._pass(clock, by)

    def _pass(self, clock: FixedClock, by: timedelta) -> None:
        clock.advance(by)
        self.waiting = [(delay - by, task) for delay, task in self.waiting]


class _Inline(_Timers):
    """Runs an ask behind the page at once, so the test reads its outcome without waiting on a thread."""

    def submit(self, task: Callable[[], None]) -> None:
        task()


class _Held(_Timers):
    """Holds each ask behind the page until the test runs it."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks: list[Callable[[], None]] = []

    def submit(self, task: Callable[[], None]) -> None:
        self.tasks.append(task)

    def run(self) -> None:
        tasks, self.tasks = self.tasks, []
        for task in tasks:
            task()


class _Threads(_Timers):
    """The host's own threads for each ask, begun by a timer the test's clock runs."""

    def submit(self, task: Callable[[], None]) -> None:
        ThreadBackground().submit(task)

    def later(self, delay: timedelta, task: Callable[[], None]) -> None:
        super().later(delay, lambda: self.submit(task))


@dataclass
class _Host:
    """One host process over the store in ``root``: a restart is a new :class:`_Host` over the same root."""

    root: Path
    hub: _Hub
    clock: FixedClock
    registered: bool = False
    background: IBackground = field(default_factory=_Inline)
    registration: HostRegistrationHolder = field(init=False)
    client: TestClient = field(init=False)

    def __post_init__(self) -> None:
        url = f"sqlite:///{self.root / 'runner.db'}"
        metadata.create_all(create_engine_from_url(url))
        config = RunnerConfig(
            root=self.root,
            db_url=url,
            name=_RUNNER_ID,
            hub_url="http://hub.example",
            public_urls=("https://runner-a.example",),
            session_secret=base64.b64decode(_SECRET),
        )
        state = HostRegistrationState.PENDING if self.registered else HostRegistrationState.UNREGISTERED
        self.registration = HostRegistrationHolder(HostRegistrationStatus(state=state))
        identity = (
            HostIdentityHolder(HostIdentity(host_id=_HOST_ID, tenant_id="tn_1", registered_at=datetime.now(UTC)))
            if self.registered
            else HostIdentityHolder()
        )
        hub_client = httpx2.Client(transport=httpx2.MockTransport(self.hub.handle), base_url="http://hub.example")
        app = create_runner_app(
            config,
            hub_http_client=hub_client,
            clock=self.clock,
            engine=create_engine_from_url(url),
            services={
                ICurrentRunnerIdentity | None: registered_identity(_RUNNER_ID, _RUNNER_ID),
                ICurrentHostRegistration: self.registration,
                ICurrentHostIdentity: identity,
                ISignInCredential: _Credential(),
                IBackground: self.background,
                IHubAnswers: host_hub_answers(self.registration),
                EventBroker | None: EventBroker(),
            },
        )
        self.client = TestClient(app, base_url="http://runner-a.example")

    @property
    def names(self) -> CookieNames:
        return CookieNames(_HOST_ID if self.registered else _RUNNER_ID)

    def answered(self) -> None:
        """The hub answers the host's report now."""
        self.registration.hold(
            HostRegistrationStatus(state=HostRegistrationState.REGISTERED, answered_at=self.clock.now())
        )

    def unreachable(self) -> None:
        self.registration.hold(HostRegistrationStatus(state=HostRegistrationState.UNREACHABLE))

    def sign_in(self, jti: str, *, verbs: tuple[str, ...] | None = ("fleet:view",)) -> str:
        """Drive the bounce; answers the session cookie, which the client now holds."""
        names = self.names
        login = self.client.get("/api/auth/login?return_to=/", follow_redirects=False)
        assert login.status_code in (302, 307), login.text
        state = login.cookies[names.bounce_state]
        self.client.cookies.set(names.bounce_state, state)
        token = self.hub.token(
            now=self.clock.now(), aud=_HOST_ID if self.registered else _RUNNER_ID, jti=jti, verbs=verbs
        )
        callback = self.client.post(
            "/api/auth/callback",
            content=f"token={token}&state={state}",
            headers={"content-type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
        assert callback.status_code == 303, callback.text
        cookie = callback.cookies[names.session]
        self.present(cookie)
        return cookie

    def present(self, cookie: str) -> None:
        self.client.cookies.clear()
        self.client.cookies.set(self.names.session, cookie)

    def page(self) -> int:
        return self.client.get(_PAGE).status_code

    def later(self, by: timedelta) -> None:
        if isinstance(self.background, _Timers):
            self.background.advance(self.clock, by)
        else:
            self.clock.advance(by)


def _host(tmp_path: Path, *, registered: bool = False, background: IBackground | None = None) -> _Host:
    return _Host(tmp_path, _Hub(), FixedClock(datetime.now(UTC)), registered, background or _Inline())


def test_a_sign_in_counts_as_a_confirmation_and_later_asks_carry_the_hosts_credential(tmp_path: Path) -> None:
    host = _host(tmp_path)
    host.sign_in("jti-1")
    host.later(FRESH - timedelta(seconds=1))
    assert host.page() == 200
    assert host.hub.asks == 0
    host.later(ASK_FIRST)
    assert host.page() == 200
    assert host.hub.credentials == ["Bearer host-token"]


def test_a_lost_grant_is_out_of_the_pages_within_fifteen_minutes_while_the_hub_answers(tmp_path: Path) -> None:
    host = _host(tmp_path)
    host.sign_in("jti-1")
    host.hub.answer = _ended
    host.later(FRESH)
    assert host.page() == 200  # served while the hub is asked behind the page
    assert host.page() == 401
    host.later(timedelta(seconds=1))
    host.sign_in("jti-2")
    assert host.page() == 200
    host.later(ASK_FIRST)
    assert host.page() == 401  # asked first
    assert host.client.get("/", follow_redirects=False).headers["location"].startswith("/api/auth/login")


@pytest.mark.parametrize("registered", [False, True], ids=["unregistered", "registered"])
def test_with_the_hub_stopped_pages_work_until_an_hour_after_the_last_confirmation(
    tmp_path: Path, registered: bool
) -> None:
    host = _host(tmp_path, registered=registered)
    if registered:
        host.answered()
    host.sign_in("jti-1")
    host.hub.answer = _unreachable
    if registered:
        host.unreachable()
    host.later(ASK_FIRST)
    assert host.page() == 200
    host.later(GRACE - ASK_FIRST - timedelta(seconds=1))
    assert host.page() == 200
    host.later(timedelta(seconds=1))
    unconfirmed = host.client.get(_PAGE)
    assert unconfirmed.status_code == 503
    assert "hub cannot be reached" in unconfirmed.json()["detail"]
    assert unconfirmed.headers["x-blizzard-sign-in"] == "unconfirmed"
    assert host.client.get("/", follow_redirects=False).status_code == 503
    identity = host.client.get("/api/auth/session")
    assert (identity.status_code, identity.json()["username"]) == (200, "alice")
    assert identity.headers["x-blizzard-sign-in"] == "unconfirmed"


@pytest.mark.parametrize("registered", [False, True], ids=["unregistered", "registered"])
def test_with_the_hub_back_in_time_the_pages_go_on(tmp_path: Path, registered: bool) -> None:
    host = _host(tmp_path, registered=registered)
    if registered:
        host.answered()
    host.sign_in("jti-1")
    host.hub.answer = _unreachable
    host.later(GRACE - timedelta(minutes=1))
    assert host.page() == 200
    host.hub.answer = _confirmed
    host.later(RETRY)
    assert host.page() == 200
    host.later(GRACE - timedelta(minutes=1))
    assert host.page() == 200


def test_after_a_restart_with_the_hub_stopped_only_a_confirmed_person_works_for_the_rest_of_their_hour(
    tmp_path: Path,
) -> None:
    hub = _Hub()
    clock = FixedClock(datetime.now(UTC))
    first = _Host(tmp_path, hub, clock, registered=True)
    first.answered()
    confirmed = first.sign_in("jti-1")

    hub.answer = _unreachable
    clock.advance(ASK_FIRST)
    restarted = _Host(tmp_path, hub, clock, registered=True)  # pending: no report answered since the start
    restarted.present(confirmed)
    assert restarted.page() == 200
    clock.advance(GRACE - ASK_FIRST)
    assert restarted.page() == 503


def test_after_a_restart_with_the_hub_stopped_a_refused_person_is_not_served(tmp_path: Path) -> None:
    hub = _Hub()
    clock = FixedClock(datetime.now(UTC))
    first = _Host(tmp_path, hub, clock)
    cookie = first.sign_in("jti-1")
    hub.answer = _ended
    clock.advance(ASK_FIRST)
    assert first.page() == 401

    hub.answer = _unreachable
    restarted = _Host(tmp_path, hub, clock)
    restarted.present(cookie)
    assert restarted.page() == 401
    assert hub.asks == 1


def test_after_a_restart_with_the_hub_stopped_a_person_with_no_recorded_confirmation_is_not_served(
    tmp_path: Path,
) -> None:
    hub = _Hub()
    clock = FixedClock(datetime.now(UTC))
    first = _Host(tmp_path, hub, clock)
    cookie = first.sign_in("jti-1")
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'runner.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM sign_in_checks")

    hub.answer = _unreachable
    restarted = _Host(tmp_path, hub, clock)
    restarted.present(cookie)
    assert restarted.page() == 503


def test_a_refused_persons_old_cookie_stays_refused_after_a_new_grant_while_a_new_sign_in_works(
    tmp_path: Path,
) -> None:
    host = _host(tmp_path)
    old = host.sign_in("jti-1")
    host.hub.answer = _ended
    host.later(ASK_FIRST)
    assert host.page() == 401

    host.hub.answer = _confirmed
    host.later(timedelta(seconds=1))
    host.sign_in("jti-2")
    assert host.page() == 200
    host.present(old)
    assert host.page() == 401
    host.later(ASK_FIRST)
    assert host.page() == 401


@pytest.mark.parametrize("answer", [lambda: httpx2.Response(401, json={}), _retired], ids=["revoked", "retired"])
def test_a_retired_credential_ends_every_session_on_the_host_at_the_next_ask(
    tmp_path: Path, answer: Callable[[], httpx2.Response]
) -> None:
    host = _host(tmp_path)
    cookie = host.sign_in("jti-1")
    host.hub.answer = answer
    host.later(ASK_FIRST)
    assert host.page() == 401
    host.present(cookie)
    host.hub.answer = _confirmed
    assert host.page() == 401


def test_a_burst_of_requests_asks_the_hub_once(tmp_path: Path) -> None:
    held = _Held()
    host = _host(tmp_path, background=held)
    host.sign_in("jti-1")
    host.later(FRESH + timedelta(minutes=1))
    assert [host.page() for _ in range(10)] == [200] * 10
    held.run()
    assert host.hub.asks == 1


def test_against_a_hub_that_stops_answering_one_ask_is_waited_for_and_later_requests_are_answered_at_once(
    tmp_path: Path,
) -> None:
    held = _Held()
    host = _host(tmp_path, background=held)
    host.sign_in("jti-1")
    host.hub.answer = _unreachable
    host.later(ASK_FIRST)
    assert host.page() == 200
    assert host.hub.asks == 1
    assert [host.page() for _ in range(10)] == [200] * 10
    assert (host.hub.asks, held.tasks) == (1, [])
    for asks in range(2, 6):  # two minutes of steady traffic: never a request waits on the hub
        host.later(RETRY)
        assert host.hub.asks == asks  # by the timer
        assert [host.page() for _ in range(3)] == [200] * 3
        assert (host.hub.asks, held.tasks) == (asks, [])


def test_an_answered_host_report_ends_an_outage(tmp_path: Path) -> None:
    held = _Held()
    host = _host(tmp_path, registered=True, background=held)
    host.answered()
    host.sign_in("jti-1")
    host.hub.answer = _unreachable
    host.later(ASK_FIRST)
    assert host.page() == 200
    host.hub.answer = _ended
    host.later(timedelta(seconds=1))
    host.answered()
    assert host.page() == 401  # asked first, the outage over
    assert (host.hub.asks, held.tasks) == (2, [])


@pytest.mark.parametrize("registered", [False, True], ids=["unregistered", "registered"])
@pytest.mark.parametrize("gap", [10, 45, 59, 61, 90, 300])
def test_a_request_after_any_gap_in_an_outage_is_answered_while_the_hub_hangs(
    tmp_path: Path, registered: bool, gap: int
) -> None:
    """Over the real background threads: the page answers while an ask of the hub would still be held."""
    host = _host(tmp_path, registered=registered, background=_Threads())
    if registered:
        host.answered()
    host.sign_in("jti-1")
    host.hub.answer = _unreachable
    host.later(ASK_FIRST)
    assert host.page() == 200
    release = threading.Event()
    waited: list[bool] = []

    def hang() -> httpx2.Response:
        waited.append(release.wait(10))
        raise httpx2.ReadTimeout("the hub hangs")

    host.hub.answer = hang
    host.later(timedelta(seconds=gap))
    try:
        assert host.page() == 200
        assert waited == []  # answered with the ask, if any, still held
    finally:
        release.set()


@pytest.mark.parametrize("gap", [ASK_FIRST, GRACE * 3], ids=["within-the-hour", "hours-later"])
def test_a_grant_lost_in_an_outage_is_felt_by_the_first_request_after_the_hub_is_back(
    tmp_path: Path, gap: timedelta
) -> None:
    host = _host(tmp_path)
    host.sign_in("jti-1")
    host.hub.answer = _unreachable
    host.later(ASK_FIRST)
    assert host.page() == 200
    host.hub.answer = _ended
    host.later(gap)
    assert host.page() == 401  # judged on the hub's answer, not on the old outage
    assert host.hub.asks == 2


async def test_an_open_page_stops_receiving_updates_once_the_session_ends(tmp_path: Path) -> None:
    """The stream's own guard over a real host's sign-in checks: frames flow while the session is served, and end at
    the first frame after the hub ended it."""
    host = _host(tmp_path)
    host.sign_in("jti-1")
    request = Request({"type": "http", "headers": [], "client": ("10.0.0.1", 1)})
    lane = _session_lane(host, request)

    async def frames() -> AsyncIterator[bytes]:
        while True:
            yield b": keepalive\n\n"

    stream = while_signed_in(frames(), lane, host.clock)
    assert await anext(stream) == b": keepalive\n\n"
    host.hub.answer = _ended
    host.later(ASK_FIRST)
    assert [frame async for frame in stream] == []
    assert host.hub.asks == 1


def _session_lane(host: _Host, request: Request) -> HumanLane:
    """The lane a stream opened under ``host``'s session cookie judges itself by."""
    app = host.client.app
    assert isinstance(app, FastAPI)
    resolver = cast("Resolver", app.state.host_resolver)
    cookie = host.client.cookies.get(host.names.session)
    assert cookie is not None
    request.scope["headers"] = [(b"cookie", f"{host.names.session}={cookie}".encode())]
    return HumanLane(
        request,
        resolver.get(IHubAuthMode),
        resolver.get(FederationSettings | None),
        resolver.get(SessionSecret),
        host.clock,
        resolver.get(SignInChecks | None),
    )


def test_against_a_hub_without_the_route_a_sign_in_lasts_as_before(tmp_path: Path) -> None:
    host = _host(tmp_path)
    host.sign_in("jti-1")
    host.hub.answer = lambda: httpx2.Response(404, json={"detail": "Not Found"})
    host.later(ASK_FIRST)
    assert host.page() == 200
    host.later(GRACE * 3)
    assert host.page() == 200


def test_a_token_without_verbs_signs_in_and_lasts_as_before(tmp_path: Path) -> None:
    host = _host(tmp_path)
    host.sign_in("jti-1", verbs=None)
    host.later(ASK_FIRST)
    assert host.page() == 200


def test_a_session_minted_before_the_upgrade_lasts_until_its_expiry(tmp_path: Path) -> None:
    host = _host(tmp_path)
    host.hub.answer = _ended
    now = host.clock.now()
    payload = {
        "username": "alice",
        "role": "guest",
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=8)).isoformat(),
    }
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=")
    signature = hmac.new(base64.b64decode(_SECRET), encoded, hashlib.sha256).hexdigest()
    host.present(f"{encoded.decode()}.{signature}")
    host.later(timedelta(hours=7))
    assert host.page() == 200
    assert host.hub.asks == 0
    host.later(timedelta(hours=1))
    assert host.page() == 401
