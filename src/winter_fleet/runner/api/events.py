"""The runner live-event stream — ``GET /api/events/stream`` (SSE), excluded from the OpenAPI
schema. Resumes from ``Last-Event-ID`` through :class:`Cursor`/:class:`Stream`; the broker is taken from the
container, ``None`` when no stream is wired, and the shutdown event from the app. While open, the stream judges its
session again by the host's sign-in checks, and ends once the session does."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import datetime, timedelta
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.events.stream import Cursor, CursorRefused, Stream
from winter_fleet.runner.api.app_roles import SessionSecret
from winter_fleet.runner.api.federation import FederationSettings, HumanLane
from winter_fleet.runner.api.wiring import shutdown_signal
from winter_fleet.runner.auth.hub_auth_mode import IHubAuthMode
from winter_fleet.runner.auth.sign_in_checks import SignInChecks
from winter_fleet.runner.events.broker import EventBroker

router = APIRouter(prefix="/api", tags=["runner"])

RESERVED_COMMENT = ": blizzard runner event stream\n\n"

#: How often, by the injected clock, an open stream judges its session again: at its next frame once this has passed.
RECHECK = timedelta(seconds=5)


@inject_sync
def _stream_lane(
    request: Request,
    auth_mode: FromDishka[IHubAuthMode],
    federation: FromDishka[FederationSettings | None],
    secret: FromDishka[SessionSecret],
    clock: FromDishka[IClock],
    checks: FromDishka[SignInChecks | None],
) -> HumanLane:
    """The lane the stream judges its session by, resolved on a worker thread as the human gate's is."""
    return HumanLane(request, auth_mode, federation, secret, clock, checks)


@router.get("/events/stream", include_in_schema=False)
@inject_sync
async def events_stream(
    request: Request,
    broker: FromDishka[EventBroker | None],
    shutdown: Annotated[asyncio.Event, Depends(shutdown_signal)],
    lane: Annotated[HumanLane, Depends(_stream_lane)],
) -> StreamingResponse:
    """Subscribe to the live event stream, resuming from ``Last-Event-ID`` if present. ``?from=latest`` skips the
    replay ring and sends only events published after the subscription registered; an unknown ``from`` value, or
    ``from=latest`` with ``?last_event_id=``, is a ``422``."""
    try:
        cursor = Cursor.of(request)
    except CursorRefused as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    stream = Stream(broker, request, cursor, RESERVED_COMMENT, shutdown)
    return StreamingResponse(while_signed_in(stream.frames(), lane, lane.clock), media_type="text/event-stream")


async def while_signed_in(frames: AsyncIterator[bytes], lane: HumanLane, clock: IClock) -> AsyncIterator[bytes]:
    """``frames`` until the session they are sent under is no longer served, judged at most every :data:`RECHECK`
    — a keepalive comes at least every 15 seconds, so a quiet stream is judged too."""
    judged: datetime | None = None
    try:
        async for frame in frames:
            now = clock.now()
            if judged is None or now - judged >= RECHECK:
                judged = now
                if not await run_in_threadpool(lane.still_signed_in):
                    return
            yield frame
    finally:
        if isinstance(frames, AsyncGenerator):
            await frames.aclose()
