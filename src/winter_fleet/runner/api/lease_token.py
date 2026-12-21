"""Reading a worker's presented lease token off a request.

The one place the accepted forms are decoded — the dedicated ``X-Winter-Lease-Token`` header or its deprecated
``X-Blizzard-Lease-Token`` spelling, falling back to a standard ``Authorization: Bearer`` — so every edge authorizes
off one rule rather than copies that could drift. Checking the token belongs to the domain."""

from __future__ import annotations

from fastapi import Request

from winter_fleet.foundation.worker_identity import LEASE_TOKEN_HEADER

__all__ = ["presented_lease_token"]

_BEARER_PREFIX = "Bearer "


def presented_lease_token(request: Request) -> str | None:
    """The lease token off ``X-Winter-Lease-Token`` or ``X-Blizzard-Lease-Token``, falling back to a standard
    ``Authorization: Bearer`` header — any form is accepted, the dedicated headers checked first. ``None`` when none
    is present, and when the two dedicated spellings disagree: the call is refused, never retried on the bearer."""
    current = request.headers.get(LEASE_TOKEN_HEADER.current)
    deprecated = request.headers.get(LEASE_TOKEN_HEADER.deprecated)
    if current and deprecated and current != deprecated:
        return None
    if dedicated := current or deprecated:
        return dedicated
    authorization = request.headers.get("authorization", "")
    if authorization.startswith(_BEARER_PREFIX):
        return authorization[len(_BEARER_PREFIX) :]
    return None
