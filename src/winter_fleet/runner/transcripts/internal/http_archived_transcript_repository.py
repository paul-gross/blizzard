"""httpx2 adapter for the archived-transcript seam — a sibling of
``src/winter_fleet/runner/hub/internal/http_hub.py``, the runner's other outbound hub adapter.

All httpx2 and pydantic-wire usage is confined here: the hub's transcript-segments read is
fetched, validated, and translated into an :class:`ArchivedTranscript`. Every outcome
reaches the caller as a value; nothing here ever raises past this boundary."""

from __future__ import annotations

import httpx2

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.transcripts.archived_repository import (
    ArchivedTranscript,
    ArchivedTranscriptStatus,
    IReadArchivedTranscriptRepository,
)
from winter_fleet.runner.transcripts.internal.segment_projection import to_turn
from winter_fleet.runner.transcripts.repository import MAX_TURNS, recent_window
from winter_fleet.wire import auth as auth_wire
from winter_fleet.wire import problem
from winter_fleet.wire import runner as runner_wire
from winter_fleet.wire import transcript_segment as transcript_segment_wire
from winter_fleet.wire.transcript_segment import LeaseTranscriptView

_log = get_logger("winter_fleet.runner.transcripts.archived")

#: The prefix every runner->hub call in this adapter goes under, matching the fleet
#: client's own (``src/winter_fleet/runner/hub/internal/http_hub.py``).
_FLEET_API = "/api/fleet"


def _answer(status: ArchivedTranscriptStatus) -> ArchivedTranscript:
    """A turn-less outcome. Built per call rather than shared as a module singleton: the
    dataclass is frozen but its ``turns`` list is not, and one aliased list is a hazard."""
    return ArchivedTranscript(status=status, turns=[], truncated=False)


class HttpArchivedTranscriptRepository:
    """Implements :class:`IReadArchivedTranscriptRepository` over an injected
    ``httpx2.Client`` already carrying the runner's own auth headers (``config.auth_headers()``,
    ``bzh:dependency-inversion``)."""

    def __init__(self, client: httpx2.Client) -> None:
        self._client = client

    def read_turns(self, *, chunk_id: str, node_id: str, epoch: int) -> ArchivedTranscript:
        path = f"{_FLEET_API}/chunks/{chunk_id}/transcript-segments"
        try:
            resp = self._client.get(path, params={"node_id": node_id, "epoch": epoch})
        except httpx2.HTTPError as exc:
            _log.error("hub unreachable for archived transcript", chunk_id=chunk_id, node_id=node_id, error=str(exc))
            return _answer("unreachable")
        if _is_refusal(resp):
            # A refusal is a definite answer, not a transport failure — the caller
            # falls back to local exactly like "holds nothing" would. Logged, never silent.
            _log.error(
                "hub refused archived transcript read", chunk_id=chunk_id, node_id=node_id, status=resp.status_code
            )
            return _answer("refused")
        if not resp.is_success:
            _log.error(
                "hub error for archived transcript",
                chunk_id=chunk_id,
                node_id=node_id,
                status=resp.status_code,
                body=resp.text[:500],
            )
            return _answer("unreachable")
        try:
            view = LeaseTranscriptView.model_validate(resp.json())
        except ValueError as exc:
            _log.error("malformed archived transcript body", chunk_id=chunk_id, node_id=node_id, error=str(exc))
            return _answer("unreachable")
        if not view.turns:
            # Nothing renderable — including the all-cap-rejected case, which the caller
            # resolves to local exactly like "holds nothing", so the two need not differ.
            return _answer("empty")
        # The same recency cap the local read applies, deliberately shared rather than
        # re-chosen: one panel renders both homes, so both must bound the payload alike.
        window, capped = recent_window(view.turns, max_turns=MAX_TURNS)
        return ArchivedTranscript(
            status="found",
            turns=[to_turn(turn, i) for i, turn in enumerate(window)],
            truncated=capped or view.truncated,
        )


_read_archived_transcript_repository_conforms: type[IReadArchivedTranscriptRepository] = (
    HttpArchivedTranscriptRepository
)


def _is_refusal(resp: httpx2.Response) -> bool:
    kinds = _REFUSAL_TYPES.get(resp.status_code)
    if kinds is None:
        return False
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    return problem.admits(payload, kinds)


_REFUSAL_TYPES: dict[int, frozenset[str]] = {
    httpx2.codes.UNAUTHORIZED: auth_wire.AUTHENTICATION_TYPES,
    httpx2.codes.FORBIDDEN: frozenset({transcript_segment_wire.LEASE_OWNERSHIP, runner_wire.RUNNER_RETIRED}),
}
