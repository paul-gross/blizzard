"""Operator-takeover wire bodies: the takeover request and its open and end responses."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel

from winter_fleet.wire.base import WireModel


class TakeoverRequest(BaseModel):
    """The takeover request body — ``force`` kills a live worker attempt first."""

    force: bool = False


class TakeoverOpenResponse(WireModel):
    """``POST /chunks/{id}/takeovers`` — ``command`` is exec'd verbatim in ``workdir``.
    ``env`` is the bounded takeover env — the lease's ``BLIZZARD_*`` identity
    (including the re-minted lease token) plus ``PATH``/``HOME``, never the daemon's full
    child env. It rides only this body; the ``command`` string stays printable-safe."""

    takeover_id: str
    command: str
    workdir: str
    env: dict[str, str] = {}
    harness_id: str | None = None


class TakeoverEndResponse(BaseModel):
    """``PATCH /chunks/{id}/takeovers/{tid}`` — the takeover is recorded closed."""

    takeover_id: str
    ended: bool


CHUNK_NOT_TAKEABLE: Final = "urn:blizzard:problem:chunk-not-takeable"


LIVE_WORKER_CONFLICT: Final = "urn:blizzard:problem:live-worker-conflict"


SUBMISSION_PENDING: Final = "urn:blizzard:problem:submission-pending"


TAKEOVER_OWNER_UNAVAILABLE: Final = "urn:blizzard:problem:takeover-owner-unavailable"


TAKEOVER_ENDED: Final = "urn:blizzard:problem:takeover-ended"


TAKEOVER_NOT_FOUND: Final = "urn:blizzard:problem:takeover-not-found"


TAKEOVER_PROBLEM_TYPES: frozenset[str] = frozenset(
    {
        CHUNK_NOT_TAKEABLE,
        LIVE_WORKER_CONFLICT,
        SUBMISSION_PENDING,
        TAKEOVER_OWNER_UNAVAILABLE,
        TAKEOVER_ENDED,
        TAKEOVER_NOT_FOUND,
    }
)
