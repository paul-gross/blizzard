"""The runner live-event stream — ``GET /api/events/stream`` (SSE), excluded from the OpenAPI
schema. Resumes from ``Last-Event-ID`` through :class:`Cursor`/:class:`Stream`; the broker is taken from the
container, ``None`` when no stream is wired, and the shutdown event from the app."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from winter_fleet.foundation.events.stream import Cursor, CursorRefused, Stream
from winter_fleet.runner.api.wiring import shutdown_signal
from winter_fleet.runner.events.broker import EventBroker

router = APIRouter(prefix="/api", tags=["runner"])

RESERVED_COMMENT = ": blizzard runner event stream\n\n"


@router.get("/events/stream", include_in_schema=False)
@inject_sync
async def events_stream(
    request: Request,
    broker: FromDishka[EventBroker | None],
    shutdown: Annotated[asyncio.Event, Depends(shutdown_signal)],
) -> StreamingResponse:
    """Subscribe to the live event stream, resuming from ``Last-Event-ID`` if present. ``?from=latest`` skips the
    replay ring and sends only events published after the subscription registered; an unknown ``from`` value, or
    ``from=latest`` with ``?last_event_id=``, is a ``422``."""
    try:
        cursor = Cursor.of(request)
    except CursorRefused as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    stream = Stream(broker, request, cursor, RESERVED_COMMENT, shutdown)
    return StreamingResponse(stream.frames(), media_type="text/event-stream")
