"""Unverified JWT claim reads, shared by the OpenAI sampler and renewer bindings and the account fingerprint —
one parse, not two, for a token's claims."""

from __future__ import annotations

import base64
import binascii
import json
from datetime import UTC, datetime

from winter_fleet.foundation.untyped import as_table


def parse_jwt_claims(token: str) -> dict[str, object] | None:
    """The claims object of a JWT, read unverified — the server remains the authority. ``None`` for any token this
    cannot read."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1]
    try:
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        return as_table(json.loads(decoded))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def parse_jwt_expiry(token: str) -> datetime | None:
    """The ``exp`` claim of a JWT, read unverified — this only lets a caller avoid spending a request on, or wait out,
    a token already dead or about to die. ``None`` for any token this cannot read."""
    claims = parse_jwt_claims(token)
    exp = claims.get("exp") if claims is not None else None
    if not isinstance(exp, int | float) or isinstance(exp, bool):
        return None
    try:
        return datetime.fromtimestamp(exp, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
