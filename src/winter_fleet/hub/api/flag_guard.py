"""The hub's route guard: one declaration holds a route behind a flag (``bzh:flag-hides-behavior``).

``@router.get("/x", **flag_guard("name"))`` adds the dependency that raises while the flag is off and the ``404`` the
route's OpenAPI entry declares; the app's one handler serves it as a
:class:`~winter_fleet.wire.flags.HubFlagOffProblem`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, Request, status
from fastapi.responses import JSONResponse

from winter_fleet.foundation.flags import FlagOffError, Flags
from winter_fleet.hub.api.problem_rendering import problem_response
from winter_fleet.wire.flags import FLAG_OFF, FlagOff, HubFlagOffProblem


def flag_guard(
    name: str, *, dependencies: Sequence[Any] = (), responses: Mapping[int | str, Any] | None = None
) -> dict[str, Any]:
    """The route keyword arguments that hold a route behind the hub flag ``name``, after the route's own ones."""

    @inject_sync
    def hold(held: FromDishka[Flags]) -> None:
        held.require_on(name)

    return {
        "dependencies": [*dependencies, Depends(hold)],
        "responses": {
            **(responses or {}),
            status.HTTP_404_NOT_FOUND: {
                "model": HubFlagOffProblem,
                "description": "The route is held behind a flag that is off.",
                "content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/HubFlagOffProblem"}}},
            },
        },
    }


def refuse_flag_off(request: Request, exc: Exception) -> JSONResponse:
    """Answer a held route while its flag is off with a ``404`` problem naming the flag."""
    assert isinstance(exc, FlagOffError)
    return problem_response(
        HubFlagOffProblem(
            type=FLAG_OFF,
            title="Not available yet",
            detail=FlagOff.of(exc.flag).message,
            flag=exc.flag,
            instance=request.url.path,
            status=status.HTTP_404_NOT_FOUND,
        )
    )
