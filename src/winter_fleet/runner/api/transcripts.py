"""The transcript read — ``GET /api/leases/{lease_id}/transcript``.

**Lease-keyed, not session-keyed**: ``session_id`` is nullable, so a session-keyed route
could only 404 a ``spawning`` lease, collapsing "agent is starting up" into "not found".
**200-always with an in-band ``reason``** while the owner resolves; **503** when it can't;
**404** means no lease with this id, ever. A closed lease stays readable."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.exceptions import HTTPException

from winter_fleet.runner.api.transcript_rendering import turn_view
from winter_fleet.runner.harness.registry import UnavailableHarnessError, UnknownHarnessError
from winter_fleet.runner.transcripts.home import ResolvedTranscript
from winter_fleet.runner.transcripts.service import TranscriptService
from winter_fleet.wire.transcript import TranscriptResponse

router = APIRouter(prefix="/api", tags=["runner"])


def _view(lease_id: str, resolved: ResolvedTranscript) -> TranscriptResponse:
    transcript = resolved.transcript
    return TranscriptResponse(
        lease_id=lease_id,
        session_id=transcript.session_id,
        available=transcript.available,
        reason=transcript.reason,
        turns=[turn_view(turn) for turn in transcript.turns],
        truncated=transcript.truncated,
        provenance=resolved.provenance,
        hub_unreachable=resolved.hub_unreachable,
    )


@router.get(
    "/leases/{lease_id}/transcript",
    response_model=TranscriptResponse,
    responses={503: {"description": "The recorded harness owner is unavailable."}},
)
@inject_sync
def get_transcript(lease_id: str, service: FromDishka[TranscriptService]) -> TranscriptResponse:
    """The lease's resolved transcript — 404 iff absent; 503 iff its owner is unavailable."""
    try:
        resolved = service.for_lease(lease_id)
    except (UnknownHarnessError, UnavailableHarnessError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"no lease {lease_id}")
    return _view(lease_id, resolved)
