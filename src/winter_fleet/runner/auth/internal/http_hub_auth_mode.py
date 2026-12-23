"""The runner's probe of the hub's auth mode.

All ``httpx2`` usage is confined here (``bzh:dependency-inversion``)."""

from __future__ import annotations

import threading
from http import HTTPStatus

import httpx2

from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.foundation.logging import get_logger

_log = get_logger("winter_fleet.runner.auth")

#: How long an unanswered probe stands before a request asks the hub again.
RETRY_SECONDS = 30.0


class HttpHubAuthMode:
    """The hub's answer to ``GET /api/auth/jwks.json``: its key set, or a ``404`` problem of type ``disabled_type``.
    Nothing else is an answer, a bare ``404`` included, since a proxy in front of a stopped hub gives one.

    An answer is held for this process's life: a hub whose mode flips after it is picked up on the next restart, not
    live. Until there is one the IdP counts as enabled, and the hub is asked at most once every
    :data:`RETRY_SECONDS`, however many requests need it."""

    def __init__(self, http_client: httpx2.Client, clock: IMonotonicClock, *, disabled_type: str) -> None:
        self._http = http_client
        self._clock = clock
        self._disabled_type = disabled_type
        self._lock = threading.Lock()
        self._enabled: bool | None = None
        self._ask_from: float | None = None

    def enabled(self) -> bool:
        if self._enabled is None:
            # Requests arriving during a probe wait for its answer rather than being refused without one.
            with self._lock:
                if self._enabled is None and self._due():
                    self._enabled = self._ask()
                    self._ask_from = self._clock.monotonic() + RETRY_SECONDS
        return self._enabled is not False

    def _due(self) -> bool:
        return self._ask_from is None or self._clock.monotonic() >= self._ask_from

    def _ask(self) -> bool | None:
        """What the hub says, or ``None`` when it did not say."""
        try:
            resp = self._http.get("/api/auth/jwks.json")
        except httpx2.HTTPError as exc:
            _log.warning("hub auth-mode probe failed; sign-in stays required", detail=str(exc))
            return None
        match resp.status_code, _decoded(resp):
            case HTTPStatus.OK, {"keys": list()}:
                return True
            case HTTPStatus.NOT_FOUND, {"type": self._disabled_type}:
                return False
            case _:
                pass
        _log.warning("hub auth-mode probe unanswered; sign-in stays required", status_code=resp.status_code)
        return None


def _decoded(resp: httpx2.Response) -> object:
    try:
        return resp.json()
    except ValueError:
        return None
