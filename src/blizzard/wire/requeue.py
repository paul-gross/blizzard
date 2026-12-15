"""Requeue wire bodies: the optional request that clears a chunk's local hold, and its response."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel


class RunnerRequeueRequest(BaseModel):
    """The optional body of ``POST /chunks/{id}/requeues`` — a ``note`` reaching every later session on the chunk
    through the hub. No body, or a blank note, is no note."""

    note: str | None = None


class RequeueResponse(BaseModel):
    """``POST /chunks/{id}/requeues`` — the local hold is cleared."""

    chunk_id: str
    requeued: bool


REQUEUE_BLOCKED_BY_TAKEOVER: Final = "urn:blizzard:problem:requeue-blocked-by-takeover"


CHUNK_NOT_REQUEUEABLE: Final = "urn:blizzard:problem:chunk-not-requeueable"


REQUEUE_PROBLEM_TYPES: frozenset[str] = frozenset({REQUEUE_BLOCKED_BY_TAKEOVER, CHUNK_NOT_REQUEUEABLE})
