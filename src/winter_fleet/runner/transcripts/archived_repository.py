"""The archived-transcript read seam — a closed lease's hub-stored segments.

Never raises on a transport failure — reaches the caller as a value instead (``bzh:repository-split``).
:data:`ArchivedTranscriptStatus`'s four outcomes drive the fallback: only ``"found"`` is
hub-sourced, ``"empty"``/``"refused"`` fall back to local, and ``"unreachable"`` becomes
the wire's hub-unreachable state only when local can't answer either."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.transcripts.repository import Turn

ArchivedTranscriptStatus = Literal["found", "empty", "refused", "unreachable"]


@domain_model
@dataclass(frozen=True)
class ArchivedTranscript:
    """The hub's answer to one ``(chunk_id, node_id, epoch)`` archived-transcript read.
    ``turns``/``truncated`` are meaningful only when ``status == "found"``, else
    empty/``False``."""

    status: ArchivedTranscriptStatus
    turns: list[Turn]
    truncated: bool


class IReadArchivedTranscriptRepository(Protocol):
    """The archived-transcript lookup seam. Read-only (``bzh:repository-split``)."""

    def read_turns(self, *, chunk_id: str, node_id: str, epoch: int) -> ArchivedTranscript:
        """The lease's hub-stored transcript, folded across every spawn generation under
        this ``(chunk_id, node_id, epoch)`` — never raises; a transport failure, a
        malformed body, or an unexpected status all resolve to ``status="unreachable"``."""
        ...
