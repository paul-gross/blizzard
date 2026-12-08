"""Requeue wire body: the response to clearing a chunk's local hold."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel


class RequeueResponse(BaseModel):
    """``POST /chunks/{id}/requeues`` — the local hold is cleared."""

    chunk_id: str
    requeued: bool


REQUEUE_BLOCKED_BY_TAKEOVER: Final = "urn:blizzard:problem:requeue-blocked-by-takeover"


CHUNK_NOT_REQUEUEABLE: Final = "urn:blizzard:problem:chunk-not-requeueable"


REQUEUE_PROBLEM_TYPES: frozenset[str] = frozenset({REQUEUE_BLOCKED_BY_TAKEOVER, CHUNK_NOT_REQUEUEABLE})
