"""The runner's SSO federation bounce, and the gates the human web lane depends on.

``login`` rehomes a browser on an undeclared origin to the canonical one, else stashes ``state`` and
``return_to`` in two short-lived cookies and redirects to the hub's authorize endpoint; ``callback``
validates the round-tripped ``state``, verifies the token, resolves a local role, and mints a session cookie. Each
session read after is judged by the host's :class:`~winter_fleet.runner.auth.sign_in_checks.SignInChecks`."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from typing import Annotated, Literal, Protocol
from urllib.parse import parse_qs, quote

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from winter_fleet.auth_core import Role
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.forwarded import TrustedProxies
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.origin import Origin
from winter_fleet.foundation.platform_tracing.attributes import annotate_caller
from winter_fleet.foundation.return_to import ReturnTo
from winter_fleet.runner.api.app_roles import SessionSecret
from winter_fleet.runner.api.resolution import host_request
from winter_fleet.runner.api.wiring import not_wired
from winter_fleet.runner.auth.hub_auth_mode import IHubAuthMode
from winter_fleet.runner.auth.jti_cache import IJtiCache
from winter_fleet.runner.auth.jwks_cache import IJwksCache
from winter_fleet.runner.auth.roles import LocalRole, RolePolicy
from winter_fleet.runner.auth.session import (
    CALLBACK_PATH,
    CookieNames,
    RunnerSession,
    SessionCookie,
    SessionLength,
    is_superuser,
    resolve_human_session,
)
from winter_fleet.runner.auth.sign_in_checks import Held, SignInChecks, Standing
from winter_fleet.runner.auth.validate import FederationToken, FederationTokenError
from winter_fleet.runner.hub.host_identity import ICurrentHostIdentity
from winter_fleet.runner.hub.host_registration import ICurrentHostRegistration
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity
from winter_fleet.runner.public_origins import PublicOrigins

_log = get_logger("winter_fleet.runner.auth")

router = APIRouter(prefix="/api/auth", tags=["auth"])

_BOUNCE_COOKIE_MAX_AGE = 600  # 10 minutes — generous for a slow hub/provider round trip

#: Origins a browser treats as potentially trustworthy whatever the scheme, so ``Secure`` holds over plain http.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class ISignInClient(Protocol):
    """Who the panel signs in as at its hub: the client id the hub's authorize endpoint and its tokens name."""

    def client_id(self) -> str | None:
        """The client id sign-in uses now, or ``None`` while the panel offers no sign-in."""
        ...

    def session_client_id(self) -> str | None:
        """The client id whose sessions are read now, or ``None`` while none is read."""
        ...


@dataclass(frozen=True)
class RunnerSignInClient:
    """An unregistered host's client: its first runner, by the id of that runner's latest registration — none
    before the first one, when the hub knows no client."""

    identity: ICurrentRunnerIdentity

    def client_id(self) -> str | None:
        current = self.identity.current()
        return current.runner_id if current is not None else None

    def session_client_id(self) -> str | None:
        return self.client_id()


@dataclass(frozen=True)
class HostSignInClient:
    """A registered host's client: the host itself, by its host id. A new sign-in needs its latest report answered with
    the identity it holds; sessions are read under that recorded identity also while the hub cannot be reached and
    before the first answer since a start. Against a hub that refuses it, answers as another or predates hosts, neither
    is offered."""

    registration: ICurrentHostRegistration
    identity: ICurrentHostIdentity

    def client_id(self) -> str | None:
        if not self.registration.current().answered_as_this_host():
            return None
        return self._recorded()

    def session_client_id(self) -> str | None:
        if not self.registration.current().reads_sessions():
            return None
        return self._recorded()

    def _recorded(self) -> str | None:
        current = self.identity.current()
        return current.host_id if current is not None else None


@dataclass(frozen=True)
class FederationSettings:
    """What the bounce and its callback read off this host's config: the declared browser
    origins, the hub it federates with, the client it signs in as there, and the role policy a federated
    identity resolves against."""

    public_origins: PublicOrigins
    hub_url: str
    client: ISignInClient
    role_policy: RolePolicy

    def client_id(self) -> str:
        """The client id sign-in uses at the hub. Sign-in waits while there is none: the hub knows no client yet,
        or the host is not answered as itself."""
        current = self.client.client_id()
        if current is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="this host has no client at its hub yet — sign-in waits for the hub to answer it",
            )
        return current

    def cookie_names(self) -> CookieNames | None:
        """The session cookie names, keyed by the client id; ``None`` while there is none, when no sign-in is
        offered and no cookie is read."""
        current = self.client.session_client_id()
        return CookieNames(current) if current is not None else None


class NeedsFederationBounce(Exception):
    """A missing or expired session on the browser-navigated surface: a plain page load must be
    redirected into ``GET /api/auth/login``, never handed a ``401`` body it cannot act on."""

    def __init__(self, return_to: str) -> None:
        self.return_to = return_to


#: The header, and its value, marking a ``503`` as an unconfirmed sign-in, so the panel can say so.
SIGN_IN_HEADER = "X-Blizzard-Sign-In"
SIGN_IN_UNCONFIRMED = "unconfirmed"


def sign_in_unconfirmed() -> HTTPException:
    """The ``503`` a session gets while the hub cannot be reached and nothing confirmed its person within the hour."""
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="the hub cannot be reached to confirm this sign-in; the page works again once it answers",
        headers={SIGN_IN_HEADER: SIGN_IN_UNCONFIRMED},
    )


def federation_settings(federation: FederationSettings | None) -> FederationSettings:
    """The federation settings; refused on an app offering no sign-in."""
    if federation is None:
        raise not_wired("federation settings")
    return federation


@dataclass(frozen=True)
class HumanLane:
    """One request's runner-local identity — resolution stays separate from what each surface
    demands of it: the served web app bounces, the human-lane API ``401``s. A session is judged by the hub's auth
    mode, the federation settings — ``None`` on an app offering no sign-in — the session secret, the clock, and the
    host's checks of its signed-in people with the hub — ``None`` to read a session by its cookie alone."""

    request: Request
    auth_mode: IHubAuthMode
    federation: FederationSettings | None
    secret: SessionSecret
    clock: IClock
    checks: SignInChecks | None = None

    @property
    def gated(self) -> bool:
        """Whether a network request needs a session: always, unless the hub has said it offers no IdP surface
        (:class:`IHubAuthMode`)."""
        return self.auth_mode.enabled()

    @property
    def session(self) -> RunnerSession | None:  # ast-grep-ignore: bzh:property-delegates
        """The resolved session (:func:`~winter_fleet.runner.auth.session.resolve_human_session`), or
        ``None`` when this lane is gated and none validly rode along. A unix-socket peer is
        ``request.client is None``."""
        return resolve_human_session(
            socket_peer=self.request.client is None, gated=lambda: self.gated, presented=self._presented
        )

    def _presented(self) -> RunnerSession | None:
        names = federation_settings(self.federation).cookie_names()
        cookie = self.request.cookies.get(names.session) if names is not None else None
        if cookie is None:
            return None
        session = SessionCookie(self.secret.value).read(cookie, now=self.clock.now())
        if session is None or self.checks is None:
            return session
        return self._checked(session)

    def _checked(self, session: RunnerSession) -> RunnerSession | None:
        """``session`` as the hub last judged its person: as issued, with the role last confirmed — the runner's own
        ``[auth]`` still first — or ``None`` once ended; a ``503`` while the hub cannot confirm it."""
        assert self.checks is not None
        match self.checks.judge(session.user_id, session.issued_at):
            case Standing.AS_ISSUED:
                return session
            case Standing.ENDED:
                return None
            case Standing.UNCONFIRMED:
                raise sign_in_unconfirmed()
            case Held(role=role):
                if role is None or role not in tuple(Role):
                    return session
                local = LocalRole(federation_settings(self.federation).role_policy, session.username, role)
                return replace(session, role=local.role)

    def still_signed_in(self) -> bool:
        """Whether the request's session is still served, judged again now — a live stream's question while open."""
        try:
            return self.session is not None
        except HTTPException:
            return False

    def demand_web(self) -> RunnerSession:
        """The served-web-app gate — the browser-navigated HTML surface mounted at ``/``."""
        session = self.session
        if session is None:
            raise NeedsFederationBounce(return_to=self.request.url.path)
        annotate_caller("board")
        return session

    def demand_api(self) -> RunnerSession:
        """The human-web-lane API gate: a ``401``, not the served surface's ``302``, since a fetch
        cannot transparently follow a cross-document redirect. A **TCP** caller with no session
        against a gated hub gets it too."""
        session = self.session
        if session is None:
            raise HTTPException(status_code=401, detail="runner session required")
        annotate_caller("board")
        return session


@dataclass(frozen=True)
class Bounce:
    """The two short-lived cookies a federation round trip rides on: the ``state`` the callback
    validates against, and where to land once it succeeds."""

    request: Request
    names: CookieNames
    trusted_proxies: TrustedProxies

    @property
    def origin(self) -> Origin:
        return Origin(self.request, self.trusted_proxies)

    @property
    def state(self) -> str | None:
        return self.request.cookies.get(self.names.bounce_state)

    @property
    def return_to(self) -> str:
        return ReturnTo(self.request.cookies.get(self.names.bounce_return)).safe

    @property
    def policy(self) -> tuple[Literal["lax", "none"], bool]:  # ast-grep-ignore: bzh:property-delegates
        """``SameSite``/``Secure``: ``None`` + ``Secure`` wherever a browser will accept ``Secure`` (an
        https or loopback origin), so the cookie survives the cross-site ``form_post`` callback; ``Lax``
        elsewhere, where a ``Secure`` cookie cannot be held at all (pinned by
        tests/component/runner/api/test_federation.py::test_bounce_cookies_are_samesite_none_secure_on_a_loopback_runner)."""
        if self.origin.secure or (self.request.url.hostname or "").lower() in _LOOPBACK_HOSTS:
            return "none", True
        return "lax", False

    def issue(self, response: Response, *, state: str, return_to: str) -> None:
        samesite, secure = self.policy
        for name, value in (
            (self.names.bounce_state, state),
            (self.names.bounce_return, ReturnTo(return_to).safe),
        ):
            response.set_cookie(
                name, value, httponly=True, samesite=samesite, secure=secure, max_age=_BOUNCE_COOKIE_MAX_AGE
            )

    def clear(self, response: Response) -> None:
        response.delete_cookie(self.names.bounce_state)
        response.delete_cookie(self.names.bounce_return)

    def matches(self, presented: str | None) -> bool:
        expected = self.state
        if not presented or not expected:
            return False
        return secrets.compare_digest(expected, presented)

    def refuse(self, detail: str) -> Response:
        response = Response(content=detail, status_code=400, media_type="text/plain")
        self.clear(response)
        return response


def require_human_session(
    request: Request,
    auth_mode: IHubAuthMode,
    federation: FederationSettings | None,
    secret: SessionSecret,
    clock: IClock,
    checks: SignInChecks | None,
) -> RunnerSession:
    """The served web app's gate, over the sign-in values the app was built with."""
    return HumanLane(request, auth_mode, federation, secret, clock, checks).demand_web()


@inject_sync
def require_human_api(
    request: Request,
    _host: Annotated[None, Depends(host_request)],
    auth_mode: FromDishka[IHubAuthMode],
    federation: FromDishka[FederationSettings | None],
    secret: FromDishka[SessionSecret],
    clock: FromDishka[IClock],
    checks: FromDishka[SignInChecks | None],
) -> RunnerSession:
    """The human web lane's API gate. It binds the host's process scope itself, so it resolves the sign-in values
    ahead of a runner lane's binding: an unauthenticated request for a runner the host does not serve answers
    ``401``, not ``404``."""
    return HumanLane(request, auth_mode, federation, secret, clock, checks).demand_api()


class SuperuserRequired(Exception):
    """The authenticated human lacks superuser authority."""


def superuser_required_response(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        media_type="application/problem+json",
        content={
            "type": "urn:blizzard:problem:superuser-required",
            "title": "superuser required",
            "status": 403,
            "detail": "superuser required",
            "code": "superuser_required",
        },
    )


def require_superuser(session: Annotated[RunnerSession, Depends(require_human_api)]) -> RunnerSession:
    """Require human superuser authority without changing the other human-lane gates."""
    if not is_superuser(session):
        raise SuperuserRequired
    return session


def _callback_url(request: Request, settings: FederationSettings) -> str:
    """The callback this bounce presents: the declared origin the browser actually reached, so the hub's
    cross-site ``form_post`` lands where the bounce cookies live. Selection is membership in the declared
    set, never construction from the request; `docs/deployment/human-auth.md` §Runner-side federation owns why."""
    origins = settings.public_origins
    arrived = request.headers.get("host")
    chosen = origins.select(arrived)
    if chosen is None:
        # Still unmatched after `login` rehomed the browser: a proxy rewriting Host.
        _log.warning(
            "no declared origin matches the arriving Host — falling back to the canonical origin",
            arrived_host=arrived,
            declared=list(origins.urls),
            falling_back_to=origins.canonical,
        )
    return f"{chosen or origins.canonical or ''}{CALLBACK_PATH}"


@router.get("/login", response_model=None)
@inject_sync
def login(
    request: Request,
    federation: FromDishka[FederationSettings | None],
    trusted_proxies: FromDishka[TrustedProxies],
    return_to: str = "/",
    rehomed: Annotated[bool, Query(include_in_schema=False)] = False,
) -> Response:
    settings = federation_settings(federation)
    origins = settings.public_origins
    arrived = request.headers.get("host")
    # Bounce cookies set on an undeclared origin (`localhost` for `127.0.0.1`) never reach the callback.
    if origins.canonical and not rehomed and origins.select(arrived) is None:
        _log.warning(
            "no declared origin matches the arriving Host — rehoming to the canonical origin",
            arrived_host=arrived,
            declared=list(origins.urls),
            rehoming_to=origins.canonical,
        )
        safe_return = quote(ReturnTo(return_to).safe, safe="")
        return RedirectResponse(f"{origins.canonical}/api/auth/login?return_to={safe_return}&rehomed=true")
    client = settings.client_id()
    state = secrets.token_urlsafe(24)
    callback_url = _callback_url(request, settings)
    target = (
        f"{settings.hub_url.rstrip('/')}/api/auth/authorize"
        f"?client={quote(client, safe='')}"
        f"&redirect_uri={quote(callback_url, safe='')}"
        f"&state={quote(state, safe='')}"
        "&response_mode=form_post"
    )
    response = RedirectResponse(target)
    Bounce(request, CookieNames(client), trusted_proxies).issue(response, state=state, return_to=return_to)
    return response


@dataclass(frozen=True)
class _TokenChecks:
    """What the callback verifies a federation token against and mints its session with: the hub's signing keys, the
    cache refusing a replayed token, the federation settings — ``None`` on an
    app offering no sign-in — the session secret, the clock, and the proxies whose forwarded headers are trusted."""

    jwks: IJwksCache
    jti_cache: IJtiCache
    federation: FederationSettings | None
    secret: SessionSecret
    clock: IClock
    trusted_proxies: TrustedProxies
    session_length: SessionLength
    sign_ins: SignInChecks | None


@inject_sync
def _token_checks(
    jwks: FromDishka[IJwksCache],
    jti_cache: FromDishka[IJtiCache],
    federation: FromDishka[FederationSettings | None],
    secret: FromDishka[SessionSecret],
    clock: FromDishka[IClock],
    trusted_proxies: FromDishka[TrustedProxies],
    session_length: FromDishka[SessionLength],
    sign_ins: FromDishka[SignInChecks | None],
) -> _TokenChecks:
    return _TokenChecks(jwks, jti_cache, federation, secret, clock, trusted_proxies, session_length, sign_ins)


@router.post("/callback")
async def callback(request: Request, checks: Annotated[_TokenChecks, Depends(_token_checks)]) -> Response:
    body = (await request.body()).decode()
    parsed = parse_qs(body)
    token = (parsed.get("token") or [None])[0]
    state = (parsed.get("state") or [None])[0]

    settings = federation_settings(checks.federation)
    jwks = checks.jwks
    jti_cache = checks.jti_cache
    clock = checks.clock
    client = settings.client_id()
    bounce = Bounce(request, CookieNames(client), checks.trusted_proxies)
    if not token or not bounce.matches(state):
        return bounce.refuse("bad or expired state")

    try:
        identity = FederationToken(token, runner_id=client, jwks=jwks, jti_cache=jti_cache, clock=clock).identity()
    except FederationTokenError as exc:
        _log.warning("federation token refused", detail=str(exc))
        return bounce.refuse("token refused")

    local = LocalRole(settings.role_policy, username=identity.username, hub_role=identity.role)
    now = clock.now()
    length = checks.session_length.current()
    session = RunnerSession(
        username=identity.username,
        role=local.role,
        issued_at=now,
        expires_at=now + length,
        user_id=identity.user_id,
    )
    if checks.sign_ins is not None:
        checks.sign_ins.signed_in(identity.user_id, role=identity.role, verbs=identity.verbs)
    cookie_value = SessionCookie(checks.secret.value).mint(session)

    response = RedirectResponse(bounce.return_to, status_code=303)
    bounce.clear(response)
    response.set_cookie(
        bounce.names.session,
        cookie_value,
        httponly=True,
        samesite="lax",
        secure=bounce.origin.secure,
        max_age=int(length.total_seconds()),
    )
    return response


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
@inject_sync
def logout(response: Response, federation: FromDishka[FederationSettings | None]) -> Response:
    """Clear the runner's own session cookie. Public, like the bounce it complements:
    logging out cannot itself require a live session, and clearing an absent cookie is a harmless no-op.
    The session is a **stateless** signed cookie, so there is nothing server-side to revoke — deleting
    it *is* the logout. It ends this runner's session only, not any hub-side session."""
    names = federation_settings(federation).cookie_names()
    if names is not None:
        response.delete_cookie(names.session)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


class RunnerAuthSessionView(BaseModel):
    """An own-identity read (``GET /api/auth/session``): whether the human surface is gated
    at all, and if so the signed-in hub username. ``auth_enabled`` false is a ``none``-mode hub, whose
    surface is authless; ``username`` is ``None`` when gated but no valid session is presented.
    ``superuser`` is whether the resolved identity holds superuser authority; an authless surface's
    implicit identity does."""

    auth_enabled: bool
    username: str | None
    superuser: bool


@router.get("/session", response_model=RunnerAuthSessionView)
@inject_sync
def read_session(
    request: Request,
    response: Response,
    auth_mode: FromDishka[IHubAuthMode],
    federation: FromDishka[FederationSettings | None],
    secret: FromDishka[SessionSecret],
    clock: FromDishka[IClock],
    checks: FromDishka[SignInChecks | None],
) -> RunnerAuthSessionView:
    """The own-identity read. Public and self-resolving: it reports the identity a request
    *would* resolve to rather than gating on one, so it never ``401``s. Under a ``none``-mode hub the
    surface is authless; under oauth it carries the signed-in username, or ``None`` when none rode
    along. While the hub cannot confirm it, it carries the cookie's own identity and marks the answer as the ``503``
    is marked, so the page keeps showing who is signed in and says the hub cannot confirm it."""
    lane = HumanLane(request, auth_mode, federation, secret, clock, checks)
    try:
        session = lane.session
    except HTTPException as exc:
        unconfirmed = SIGN_IN_HEADER in (exc.headers or {})  # only :func:`sign_in_unconfirmed` sets it
        if unconfirmed:
            response.headers[SIGN_IN_HEADER] = SIGN_IN_UNCONFIRMED
        session = replace(lane, checks=None).session if unconfirmed else None
    if not lane.gated:
        return RunnerAuthSessionView(auth_enabled=False, username=None, superuser=is_superuser(session))
    return RunnerAuthSessionView(
        auth_enabled=True,
        username=session.username if session is not None else None,
        superuser=is_superuser(session),
    )
