"""Verify a hub-signed federation JWT.

``kid``-selected signature verification against the cached hub JWKS, ``aud == this runner_id``, a
required ``exp`` and an optional ``iat``, each with ±30s leeway judged against the injected clock
(:meth:`FederatedIdentity.from_claims`), and a replayed ``jti``
refused via the store-backed single-use cache. Every failure collapses to one :class:`FederationTokenError`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

import jwt

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.auth.jti_cache import IJtiCache
from winter_fleet.runner.auth.jwks_cache import IJwksCache

#: The ±30s clock-skew leeway: applied to ``exp`` and ``iat`` by :meth:`FederatedIdentity.from_claims`,
#: against the injected clock.
CLOCK_SKEW_LEEWAY_SECONDS = 30

#: The claims a federation token must carry; ``exp`` too, else its ``jti`` could replay unretained.
REQUIRED_CLAIMS = ("jti", "sub", "username", "role", "exp")


class FederationTokenError(Exception):
    """A presented federation token failed validation — bad signature, wrong
    audience, expired (past the leeway), malformed, or a replayed ``jti``."""


@domain_model
@dataclass(frozen=True)
class FederatedIdentity:
    """The claims a validated federation token resolves to. ``verbs`` are those the person holds across the tenant
    when the token carries them, ``None`` from a hub that predates them; a runner records them with each confirmation
    and gates on ``role``."""

    user_id: str
    username: str
    email: str | None
    role: str
    verbs: tuple[str, ...] | None = None

    @classmethod
    def from_claims(cls, claims: Mapping[str, object], *, now: datetime) -> FederatedIdentity:
        """The identity a signature-verified token's ``claims`` carry at ``now`` — raising
        :class:`FederationTokenError` when a required claim is missing or the token expired
        past the leeway."""
        if any(not claims.get(name) for name in REQUIRED_CLAIMS):
            raise FederationTokenError("token is missing a required claim")
        if jti_retention(claims) <= now:
            raise FederationTokenError("token expired")
        if "iat" in claims:
            issued_at = claims["iat"]
            if isinstance(issued_at, bool) or not isinstance(issued_at, int | float):
                raise FederationTokenError("token issue time is not a timestamp")
            try:
                issued = datetime.fromtimestamp(issued_at, tz=UTC)
            except (OverflowError, OSError, ValueError) as exc:
                raise FederationTokenError("token issue time is not a timestamp") from exc
            if issued > now + timedelta(seconds=CLOCK_SKEW_LEEWAY_SECONDS):
                raise FederationTokenError("token is not yet valid")
        email = claims.get("email")
        verbs = _verbs(claims.get("verbs"))
        return cls(
            user_id=str(claims["sub"]),
            username=str(claims["username"]),
            email=str(email) if email is not None else None,
            role=str(claims["role"]),
            verbs=verbs,
        )


def _verbs(claim: object) -> tuple[str, ...] | None:
    """The ``verbs`` claim, ``None`` when absent — raising :class:`FederationTokenError` when it is not a list of
    strings."""
    if claim is None:
        return None
    if not isinstance(claim, list):
        raise FederationTokenError("token verbs are not a list of verbs")
    items = cast("list[object]", claim)
    verbs = tuple(verb for verb in items if isinstance(verb, str))
    if len(verbs) != len(items):
        raise FederationTokenError("token verbs are not a list of verbs")
    return verbs


def jti_retention(claims: Mapping[str, object]) -> datetime:
    """Until when a token is accepted, and so its ``jti`` remembered against replay: its own ``exp``
    plus the clock-skew leeway — raising :class:`FederationTokenError` when ``exp`` is not a timestamp."""
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, int | float):
        raise FederationTokenError("token expiry is not a timestamp")
    return datetime.fromtimestamp(exp, tz=UTC) + timedelta(seconds=CLOCK_SKEW_LEEWAY_SECONDS)


@dataclass(frozen=True)
class FederationToken:
    """One presented federation token, and everything it is judged against."""

    raw: str
    runner_id: str
    jwks: IJwksCache
    jti_cache: IJtiCache
    clock: IClock

    def identity(self) -> FederatedIdentity:
        """The claims, once signature, audience, expiry and single-use all hold —
        raising :class:`FederationTokenError` otherwise."""
        try:
            header = jwt.get_unverified_header(self.raw)
        except jwt.PyJWTError as exc:
            raise FederationTokenError(f"malformed token: {exc}") from exc
        kid = header.get("kid")
        key = self.jwks.key_for(kid) if kid else None
        if key is None:
            raise FederationTokenError(f"no JWKS key matches kid {kid!r}")
        try:
            claims = jwt.decode(
                self.raw,
                key=key,
                algorithms=["RS256"],
                audience=self.runner_id,
                leeway=CLOCK_SKEW_LEEWAY_SECONDS,
                # Expiry and issue time are judged against the injected clock by the model, not PyJWT's wall clock.
                options={"verify_exp": False, "verify_iat": False},
            )
        except jwt.PyJWTError as exc:
            raise FederationTokenError(f"token invalid: {exc}") from exc

        identity = FederatedIdentity.from_claims(claims, now=self.clock.now())
        jti = str(claims["jti"])
        if not self.jti_cache.check_and_record(jti, aud=self.runner_id, expires_at=jti_retention(claims)):
            raise FederationTokenError(f"jti {jti!r} already used (replay)")
        return identity
