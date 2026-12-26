"""The host's ask of its hub whether a person it signed in may still be signed in there.

All ``httpx2`` usage is confined here (``bzh:dependency-inversion``)."""

from __future__ import annotations

from http import HTTPStatus
from typing import Protocol, cast

import httpx2

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.untyped import as_table
from winter_fleet.runner.auth.sign_in_checks import Confirmed, ISignInConfirmer, Unconfirmed

_log = get_logger("winter_fleet.runner.auth")

CONFIRM_PATH = "/api/fleet/sign-ins/confirm"


class ISignInCredential(Protocol):
    """The credential the host asks with: its host token once registered, else its first served runner's token."""

    def auth_headers(self) -> dict[str, str]:
        """The ``Authorization`` header carrying it; empty while the host holds none."""
        ...


class HttpSignInConfirmer:
    """``POST /api/fleet/sign-ins/confirm`` over the app's hub client, under ``credential``. ``200`` confirms;
    ``403 sign-in-ended`` refuses the person; ``401`` or any other ``403`` refuses the credential; ``404`` is a hub
    without the route; anything else, or no response, is no answer. ``ended_type`` is the problem type refusing the
    person."""

    def __init__(self, http_client: httpx2.Client, credential: ISignInCredential, *, ended_type: str) -> None:
        self._http = http_client
        self._credential = credential
        self._ended_type = ended_type

    def confirm(self, user_id: str) -> Confirmed | Unconfirmed:
        headers = self._credential.auth_headers()
        if not headers:
            return Unconfirmed.NO_CREDENTIAL
        try:
            resp = self._http.post("/api/fleet/sign-ins/confirm", json={"user_id": user_id}, headers=headers)
        except httpx2.HTTPError as exc:
            _log.warning("sign-in check unanswered", detail=str(exc))
            return Unconfirmed.NO_ANSWER
        match resp.status_code:
            case HTTPStatus.OK:
                return _confirmed(resp)
            case HTTPStatus.FORBIDDEN if _problem_type(resp) == self._ended_type:
                return Unconfirmed.SIGN_IN_ENDED
            case HTTPStatus.UNAUTHORIZED | HTTPStatus.FORBIDDEN:
                return Unconfirmed.CREDENTIAL_REFUSED
            case HTTPStatus.NOT_FOUND:
                return Unconfirmed.NO_ROUTE
            case _:
                _log.warning("sign-in check unanswered", status_code=resp.status_code)
                return Unconfirmed.NO_ANSWER


_confirmer_conforms: type[ISignInConfirmer] = HttpSignInConfirmer


def _confirmed(resp: httpx2.Response) -> Confirmed | Unconfirmed:
    """The ``200``'s role and verbs, read as the open strings they arrive as; a body without them is no answer."""
    decoded = as_table(_decoded(resp))
    role = decoded.get("role") if decoded is not None else None
    verbs = decoded.get("verbs") if decoded is not None else None
    if isinstance(role, str) and isinstance(verbs, list):
        held = tuple(verb for verb in cast("list[object]", verbs) if isinstance(verb, str))
        if len(held) == len(cast("list[object]", verbs)):
            return Confirmed(role=role, verbs=held)
    _log.warning("sign-in check answered an unreadable confirmation")
    return Unconfirmed.NO_ANSWER


def _problem_type(resp: httpx2.Response) -> object:
    decoded = as_table(_decoded(resp))
    return decoded.get("type") if decoded is not None else None


def _decoded(resp: httpx2.Response) -> object:
    try:
        return resp.json()
    except ValueError:
        return None
