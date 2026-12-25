"""The acts on a chunk — who did what to it, newest first."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems
from winter_fleet.hub.api.access import RequestAccess, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.locators import of_chunk
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.usernames import Usernames, username_of, usernames
from winter_fleet.hub.auth.reach import TENANT
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.accountability.model import Act, ViaKind
from winter_fleet.hub.domain.accountability.ports import IReadActRepository
from winter_fleet.hub.domain.kernel.pagination import DEFAULT_LIMIT, MAX_LIMIT, MalformedCursor
from winter_fleet.wire.act import ActPageView, ActView, IdentityRef, PersonRef, SubjectRef

router = APIRouter(
    prefix="/api", tags=["chunks"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


@router.get(
    "/chunks/{chunk_id}/acts",
    response_model=ActPageView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk))],
)
@inject_sync
def list_chunk_acts(
    chunk_id: str,
    acts: FromDishka[IReadActRepository],
    users: FromDishka[IReadUserRepository],
    access: RequestAccess,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> ActPageView:
    """Who did what to CHUNK, newest first, each person by their current username. ``cursor`` is a prior page's
    ``next_cursor``; 422 for one that names no act on CHUNK. 404 for an unknown chunk or one the caller cannot see. A
    runner's name is shown only to a caller holding ``fleet:view`` across the tenant."""
    try:
        page = acts.chunk_acts(chunk_id, cursor=cursor, limit=limit)
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    people = usernames(users, [act.user_id for act in page.acts])
    names_runners = access.allows(Permission.FLEET_VIEW, TENANT)
    return ActPageView(
        entries=[_view(act, people, names_runners=names_runners) for act in page.acts], next_cursor=page.next_cursor
    )


def _view(act: Act, people: Usernames, *, names_runners: bool) -> ActView:
    return ActView(
        act_id=act.act_id,
        at=iso_utc(act.at),
        kind=act.kind,
        verb=act.verb,
        subject=SubjectRef(kind=act.subject.kind, id=act.subject.id, name=act.subject.name),
        person=None if act.user_id is None else PersonRef(user_id=act.user_id, name=username_of(people, act.user_id)),
        identity=None if act.identity is None else IdentityRef(identity_id=act.identity[0], name=act.identity[1]),
        via=str(act.via),
        via_name=act.via_name if act.via is not ViaKind.RUNNER or names_runners else None,
    )
