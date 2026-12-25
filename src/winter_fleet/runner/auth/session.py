"""The runner's own local session — a signed, stateless ``HttpOnly`` cookie.

A small JSON payload HMAC-signed with a caller-supplied secret (``bzh:injected-clock`` for
the timestamps). A session verifies only under the secret that signed it, until it expires; whether the hub still
lets its person in is judged apart from the cookie (:mod:`~winter_fleet.runner.auth.sign_in_checks`)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from winter_fleet.auth_core import Role
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.roles import domain_model

_COOKIE_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9!#$%&'*+.^_`|~-]")
#: The federation callback route, owned here so the registered URI set and the URL the bounce
#: presents cannot drift.
CALLBACK_PATH = "/api/auth/callback"


class SessionLength:
    """How long a sign-in minted now lasts — the host's ``auth.session_seconds`` in force, read on each sign-in."""

    def __init__(self, read: Callable[[], int]) -> None:
        self._read = read

    def current(self) -> timedelta:
        return timedelta(seconds=self._read())

    def hold(self, read: Callable[[], int]) -> None:
        self._read = read


@domain_model
@dataclass(frozen=True)
class CookieNames:
    """The runner's cookie names, namespaced by its hub id — browsers scope cookies by host and ignore
    the port, and two same-host runners may share a name, so nothing else keeps them from sharing one
    jar and overwriting each other's session. A character outside RFC 6265's cookie-name ``token`` set
    becomes ``_``."""

    runner_id: str

    @property
    def _suffix(self) -> str:
        return _COOKIE_NAME_UNSAFE.sub("_", self.runner_id)

    @property
    def session(self) -> str:
        return f"bz_runner_session_{self._suffix}"

    @property
    def bounce_state(self) -> str:
        return f"bz_runner_bounce_state_{self._suffix}"

    @property
    def bounce_return(self) -> str:
        return f"bz_runner_bounce_return_{self._suffix}"


@domain_model
@dataclass(frozen=True)
class RunnerSession:
    """One sign-in to the runner's pages. ``user_id`` is the hub's id of the person, the token's ``sub``: ``None`` on a
    session minted before sessions kept it, which the host never checks with the hub again. ``verbs`` are those the
    person holds now, as the token or the hub's latest answer gave them; ``None`` while the runner's own ``[auth]``
    names the person's role, or for a session the hub has not described."""

    username: str
    role: Role
    issued_at: datetime
    expires_at: datetime
    user_id: str | None = None
    verbs: tuple[str, ...] | None = None


@domain_model
@dataclass(frozen=True)
class SessionCookie:
    """The cookie's two halves — a base64url JSON payload and its HMAC-SHA256 tag — under
    the one per-process secret both minting and reading are keyed on."""

    secret: bytes

    def mint(self, session: RunnerSession) -> str:
        payload = json.dumps(
            {
                "username": session.username,
                "role": session.role.value,
                "issued_at": iso_utc(session.issued_at),
                "expires_at": iso_utc(session.expires_at),
                **({"user_id": session.user_id} if session.user_id is not None else {}),
            }
        ).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
        return f"{encoded.decode()}.{self._sign(encoded)}"

    def read(self, cookie: str, *, now: datetime) -> RunnerSession | None:
        """The signed cookie's contents, or ``None`` on a bad signature, malformed payload,
        or an expired session — the three are indistinguishable to the caller."""
        try:
            encoded, signature = cookie.split(".", 1)
        except ValueError:
            return None
        if not hmac.compare_digest(signature, self._sign(encoded.encode())):
            return None
        try:
            padded = encoded + "=" * (-len(encoded) % 4)
            raw = json.loads(base64.urlsafe_b64decode(padded.encode()))
            expires_at = datetime.fromisoformat(raw["expires_at"])
            issued_at = datetime.fromisoformat(raw["issued_at"])
            role = Role(raw["role"])
            username = str(raw["username"])
            user_id = raw.get("user_id")
            if user_id is not None and not isinstance(user_id, str):
                return None
        except (ValueError, KeyError, TypeError):
            return None
        if expires_at <= now:
            return None
        return RunnerSession(
            username=username, role=role, issued_at=issued_at, expires_at=expires_at, user_id=user_id or None
        )

    def _sign(self, value: bytes) -> str:
        return hmac.new(self.secret, value, hashlib.sha256).hexdigest()


#: The implicit identity a request resolves to when its access control lies elsewhere (unix socket, or no IdP).
IMPLICIT_SESSION = RunnerSession(
    username="operator",
    role=Role.SUPERUSER,
    issued_at=datetime.fromtimestamp(0, tz=UTC),
    expires_at=datetime.fromtimestamp(2**31 - 1, tz=UTC),
)


def is_superuser(session: RunnerSession | None) -> bool:
    """Whether ``session`` carries superuser authority. ``None`` (gated, with no session presented)
    is never a superuser."""
    return session is not None and session.role is Role.SUPERUSER


def resolve_human_session(
    *, socket_peer: bool, gated: Callable[[], bool], presented: Callable[[], RunnerSession | None]
) -> RunnerSession | None:
    """One request's runner-local identity. A unix-socket peer (whose access control is the
    socket file's permissions) and an ungated hub both get :data:`IMPLICIT_SESSION`, whatever
    cookie rode along; otherwise the validly presented session, or ``None``. ``gated`` and
    ``presented`` are asked only when the answer needs them, so a socket peer never probes the hub."""
    if socket_peer or not gated():
        return IMPLICIT_SESSION
    return presented()
